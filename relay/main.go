package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"net/netip"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
)

type peer struct {
	conn     *websocket.Conn
	session  string
	inst     string
	multi    bool
	directMu sync.Mutex
	direct   *dtSession
	upload   *imageCache
}

func (p *peer) swapDirect(s *dtSession) *dtSession {
	p.directMu.Lock()
	old := p.direct
	p.direct = s
	p.directMu.Unlock()
	return old
}

func (p *peer) clearDirect(s *dtSession) {
	p.directMu.Lock()
	if p.direct == s {
		p.direct = nil
	}
	p.directMu.Unlock()
}

func (p *peer) activeDirect() *dtSession {
	p.directMu.Lock()
	s := p.direct
	p.directMu.Unlock()
	if s != nil && s.isReady() && (!s.probing || s.selected.Load()) {
		return s
	}
	return nil
}

func (p *peer) closeDirect() {
	if old := p.swapDirect(nil); old != nil {
		old.close()
	}
}

type relay struct {
	mu      sync.Mutex
	keys    map[string]string
	clients map[string]*peer
	phones  map[string]*peer
	direct  *dtHub
	pairing
}
type device struct {
	ID      string `json:"id"`
	Session string `json:"session"`
}
type frame struct {
	device
	Payload json.RawMessage `json:"payload"`
}

func newRelay(keys map[string]string) *relay {
	return &relay{phones: make(map[string]*peer), keys: keys, clients: make(map[string]*peer)}
}

var (
	instPattern    = regexp.MustCompile("^[A-Za-z0-9_-]{16,64}$")
	updatesPattern = regexp.MustCompile("^(latest[.]json|nexus-[0-9]+[.](zip|apk))$")
)

func allowPrivateSource(remoteAddr string) bool {
	ap, err := netip.ParseAddrPort(remoteAddr)
	if err != nil {
		return false
	}
	addr := ap.Addr().Unmap()
	return addr.IsLoopback()
}

func privateGuard(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !allowPrivateSource(r.RemoteAddr) || len(r.Header.Values("Origin")) > 0 {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		next.ServeHTTP(w, r)
	})
}

func (h *relay) routes(public bool) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Write([]byte("nexus-relay ok\n"))
	})
	mobile := modelProxy()
	mux.HandleFunc("/ws", func(w http.ResponseWriter, r *http.Request) {
		// Mobile model calls share the WebSocket ingress path.
		if r.URL.Query().Has("mobile") {
			h.mobileChat(w, r, mobile)
			return
		}
		h.serveSocket(w, r, !public)
	})
	if dir := os.Getenv("NEXUS_RELEASES"); dir != "" {
		mux.HandleFunc("GET /updates/{file}", func(w http.ResponseWriter, r *http.Request) {
			name := r.PathValue("file")
			if !updatesPattern.MatchString(name) {
				http.NotFound(w, r)
				return
			}
			w.Header().Set("Cache-Control", "no-store")
			http.ServeFile(w, r, dir+"/"+name)
		})
	}
	if h.admin != "" {
		if !public {
			mux.HandleFunc("POST /desktop", h.desktop)
			mux.HandleFunc("POST /pair", h.redeem)
		} else {
			mux.HandleFunc("POST /pair", func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Query().Get("device") == "mac" {
					w.Header().Set("Cache-Control", "no-store")
					w.WriteHeader(http.StatusForbidden)
					return
				}
				h.redeem(w, r)
			})
		}
		mux.HandleFunc("GET /quota", h.quota)
	}
	if !public {
		proxy := modelProxy()
		mux.HandleFunc("POST /nexus/responses", h.upload(proxy))
		mux.HandleFunc("POST /nexus/v1/responses", h.upload(proxy))
		for _, route := range []string{"/v1/models", "/v1/responses", "/v1/chat/completions", "/models", "/responses", "/chat/completions"} {
			mux.Handle(route, proxy)
		}
		return privateGuard(mux)
	}
	return mux
}

func listenAndServe(addr string, handler http.Handler) error {
	ap, err := netip.ParseAddrPort(addr)
	if err != nil || !ap.Addr().Unmap().IsLoopback() {
		return errors.New("listeners require a loopback IP and port")
	}
	server := http.Server{Addr: addr, Handler: handler, ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second}
	return server.ListenAndServe()
}

func main() {
	// The original AGENT_TOKEN remains the only target for legacy phones.
	keys := map[string]string{"": os.Getenv("PHONE_TOKEN"), "default": os.Getenv("AGENT_TOKEN")}
	valid := regexp.MustCompile("^[A-Za-z0-9_-]{1,40}$")
	for _, entry := range os.Environ() {
		name, value, _ := strings.Cut(entry, "=")
		if id, ok := strings.CutPrefix(name, "AGENT_TOKEN_"); ok {
			if !valid.MatchString(id) || id == "default" || id == "mac" {
				log.Fatal("invalid device ID")
			}
			keys[id] = value
		}
	}
	used := map[string]bool{}
	for _, key := range keys {
		if len(key) < 43 || used[key] {
			log.Fatal("each endpoint needs its own relay credential")
		}
		used[key] = true
	}
	h := newRelay(keys)
	if used[os.Getenv("NEXUS_DESKTOP_TOKEN")] {
		log.Fatal("admin credential must be distinct")
	}
	if os.Getenv("NEXUS_UPSTREAM_URL") != "" && upstreamURL() == nil {
		log.Fatal("expected an HTTPS upstream origin or loopback HTTP")
	}
	h.loadPairing()
	directPort := 0
	if raw := os.Getenv("NEXUS_DIRECT_PORT"); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 0 || n > 65535 {
			log.Fatal("invalid NEXUS_DIRECT_PORT")
		}
		directPort = n
	}
	if directPort > 0 {
		hub, err := startDirectHub(h, directPort)
		if err != nil {
			log.Printf("direct UDP disabled: %v", err)
		} else {
			h.direct = hub
			defer hub.close()
		}
	}
	publicAddr := os.Getenv("NEXUS_PUBLIC_ADDR")
	if publicAddr == "" {
		publicAddr = "127.0.0.1:9180"
	}

	errCh := make(chan error, 8)
	if raw := os.Getenv("NEXUS_PRIVATE_ADDR"); raw != "" {
		privateHandler := h.routes(false)
		for _, part := range strings.Split(raw, ",") {
			addr := strings.TrimSpace(part)
			if addr == "" {
				continue
			}
			go func(a string) { errCh <- listenAndServe(a, privateHandler) }(addr)
		}
	}
	publicHandler := h.routes(true)
	go func() { errCh <- listenAndServe(publicAddr, publicHandler) }()
	log.Fatal(<-errCh)
}

func (p *peer) write(typ websocket.MessageType, data []byte) {
	if typ == websocket.MessageText {
		if ds := p.activeDirect(); ds != nil {
			if bytes.Contains(data, []byte(`"fileChunk"`)) && ds.feedFileChunk(data) {
				return
			}
			if ds.sendMsg(dtLaneCtrl, data) {
				return
			}
		}
	}
	p.writeSocket(typ, data)
}

// Path measurements must travel over the WebSocket even after UDP activation.
func (p *peer) writeSocket(typ websocket.MessageType, data []byte) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	if err := p.conn.Write(ctx, typ, data); err != nil {
		p.conn.CloseNow()
	}
}
func (p *peer) json(v any) {
	data, err := json.Marshal(v)
	if err == nil {
		p.write(websocket.MessageText, data)
	}
}

// Serialize changes to the registry and snapshot publication in the same order.
func (h *relay) publish(only ...*peer) {

	list := []device{}
	for id := range h.keys {
		if id == "" {
			continue
		}
		d := device{ID: id}
		if p := h.clients[id]; p != nil {
			d.Session = p.session
		}
		list = append(list, d)
	}
	if h.mac != "" {
		d := device{ID: "mac"}
		if p := h.clients[d.ID]; p != nil {
			d.Session = p.session
		}
		list = append(list, d)
	}
	sort.Slice(list, func(i, j int) bool { return list[i].ID < list[j].ID })
	for _, phone := range h.phones {
		if phone.multi && (len(only) == 0 || phone == only[0]) {
			phone.json(map[string]any{"type": "devices", "devices": list})
		}
	}
}
func (h *relay) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	h.serveSocket(w, r, false)
}
func (h *relay) serveSocket(w http.ResponseWriter, r *http.Request, private bool) {
	id, ok := "", false
	for name, k := range h.keys {
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+k)) == 1 {
			id, ok = name, true
		}
	}
	slot := "usb"
	if !ok {
		h.mu.Lock()
		slot = h.phoneSlot(r)
		if h.matchMac(r) {
			id = "mac"
			ok = true
		}
		h.mu.Unlock()
	}
	paired := !ok && slot != ""
	if (!ok && !paired) || len(r.Header.Values("Authorization")) != 1 || len(r.Header.Values("Origin")) != 0 {
		w.WriteHeader(401)
		return
	}
	if id == "" && h.direct != nil {
		w.Header().Set("Nexus-Direct", "stable-v1")
	}
	var upload *imageCache
	if private && id != "" && r.Header.Get(uploadHeader) == "images-v1" {
		upload = &imageCache{token: rand.Text()}
		defer upload.clear()
		w.Header().Set(uploadHeader, upload.token)
	}
	c, err := websocket.Accept(w, r, nil)
	if err != nil {
		return
	}
	defer c.CloseNow()
	c.SetReadLimit(1 << 20)
	p := &peer{conn: c, session: rand.Text(), upload: upload}
	if id != "" || r.URL.Query().Get("v") == "3" {
		if inst := r.URL.Query().Get("inst"); instPattern.MatchString(inst) {
			p.inst = inst
		}
	}
	h.mu.Lock()
	if paired && h.phoneSlot(r) != slot {
		h.mu.Unlock()
		return
	}
	registry, key := h.clients, id
	if id == "" {
		registry, key = h.phones, slot
	}
	if old := registry[key]; old != nil {
		if p.inst != "" && old.inst == p.inst {
			old.closeDirect()
			old.conn.CloseNow()
		} else {
			h.mu.Unlock()
			c.Close(websocket.StatusPolicyViolation, "already connected")
			return
		}
	}
	p.multi = r.URL.Query().Get("v") == "2" || r.URL.Query().Get("v") == "3"
	registry[key] = p
	if id == "" {
		h.publish(p)
	} else {
		h.publish()
	}
	h.mu.Unlock()
	defer func() {
		p.closeDirect()
		h.mu.Lock()
		if registry[key] == p {
			delete(registry, key)
			if id != "" {
				h.publish()
			}
		}
		h.mu.Unlock()
	}()
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	go func() {
		// An active mobile connection may survive a radio stall longer than
		// the desktop ping budget. Keep the desktop failure detector unchanged.
		budget := 12 * time.Second
		if id == "" {
			budget = 20 * time.Second
		}
		ticker := time.NewTicker(25 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				ping, stop := context.WithTimeout(ctx, budget)
				err := c.Ping(ping)
				stop()
				if err != nil {
					c.CloseNow()
					return
				}
			}
		}
	}()
	for {
		typ, data, err := c.Read(ctx)
		if err != nil {
			return
		}
		h.mu.Lock()
		if id != "" {
			dest := "usb"
			if p.multi {
				var msg map[string]json.RawMessage
				if json.Unmarshal(data, &msg) != nil || json.Unmarshal(msg["_phone"], &dest) != nil {
					h.mu.Unlock()
					continue
				}
				delete(msg, "_phone")
				if p.upload != nil {
					p.upload.progress(msg)
				}
				data, _ = json.Marshal(msg)
			}
			phone := h.phones[dest]
			h.mu.Unlock()
			if phone == nil {
				continue
			}
			if phone.multi {
				if typ == websocket.MessageText && json.Valid(data) {
					phone.json(frame{device{id, p.session}, data})
				}
			} else if id == "default" {
				phone.write(typ, data)
			}
			continue
		}
		if p.multi && len(data) < 8192 && bytes.Contains(data, []byte(`"direct`)) {
			var peek struct {
				Type string `json:"type"`
				SID  string `json:"sid"`
				Seq  int    `json:"seq"`
			}
			if json.Unmarshal(data, &peek) == nil && (peek.Type == "directOffer" || peek.Type == "directUse" || peek.Type == "directStop" || peek.Type == "directPing") {
				h.mu.Unlock()
				if peek.Type == "directOffer" {
					if h.direct != nil {
						h.direct.acceptOffer(p, slot, data)
					}
				} else {
					p.selectPath(peek.Type, peek.SID, peek.Seq)
				}
				continue
			}
		}
		h.mu.Unlock()
		h.routePhoneMessage(p, slot, typ, data)
	}
}

func (h *relay) handlePhoneMessage(p *peer, slot string, data []byte) {
	h.routePhoneMessage(p, slot, websocket.MessageText, data)
}

func (h *relay) routePhoneMessage(p *peer, slot string, typ websocket.MessageType, data []byte) {
	h.mu.Lock()
	if h.phones[slot] != p {
		h.mu.Unlock()
		return
	}
	multi := p.multi
	var f frame
	if multi {
		if string(data) == `{"type":"quota"}` {
			h.mu.Unlock()
			p.json(map[string]any{"type": "quota", "quota": snapshot()})
			return
		}
		if json.Unmarshal(data, &f) != nil || f.ID == "" || len(f.Payload) == 0 {
			h.mu.Unlock()
			p.json(map[string]string{"type": "error", "message": "device required"})
			return
		}
		data = f.Payload
		typ = websocket.MessageText
	} else {
		f.ID = "default"
	}
	target := h.clients[f.ID]
	h.mu.Unlock()
	if target == nil || multi && target.session != f.Session {
		if !multi {
			p.conn.Close(websocket.StatusTryAgainLater, "peer offline")
			return
		}
		p.json(map[string]string{"type": "unavailable", "id": f.ID, "session": f.Session})
		return
	}
	if target.multi {
		var msg map[string]json.RawMessage
		if json.Unmarshal(data, &msg) != nil || msg == nil {
			return
		}
		msg["_phone"], _ = json.Marshal(slot)
		data, _ = json.Marshal(msg)
	} else if slot != "usb" {
		return
	}
	target.write(typ, data)
}
