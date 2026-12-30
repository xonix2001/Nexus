package main

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/coder/websocket"
)

const (
	dtVersion       = 0x4E // 'N' - disjoint from STUN/DTLS/RTP per RFC 7983
	dtDirC2S        = 1
	dtDirS2C        = 2
	dtHeaderLen     = 26
	dtTagLen        = 16
	dtMaxFrag       = 1100
	dtMaxFrags      = 1024
	dtMaxFileChunk  = 1100
	dtFileWindow    = 256
	dtLaneCtrl      = 0
	dtLaneFile      = 1
	dtLaneHTTP      = 2
	dtTypePunch     = 0x01
	dtTypePunchAck  = 0x02
	dtTypeKeepalive = 0x03
	dtTypeKeepAck   = 0x04
	dtTypeMsgFrag   = 0x10
	dtTypeMsgAck    = 0x11
	dtTypeFileData  = 0x20
	dtTypeFileAck   = 0x21
	dtMaxFileSize   = 100 * 1024 * 1024
	dtIdleTimeout   = 40 * time.Second
)

var (
	sharedSpace    = netip.MustParsePrefix("100.64.0.0/10")
	dtAllowedPaths = map[string]bool{
		"/v1/models":           true,
		"/v1/responses":        true,
		"/v1/chat/completions": true,
	}
)

func dtHKDF(salt, secret []byte, info string) []byte {
	prkMac := hmac.New(sha256.New, salt)
	prkMac.Write(secret)
	prk := prkMac.Sum(nil)
	okmMac := hmac.New(sha256.New, prk)
	okmMac.Write([]byte(info))
	okmMac.Write([]byte{1})
	return okmMac.Sum(nil)
}

type dtReplay struct {
	maxSeq uint64
	bits   [8]uint64 // 512-packet sliding window
	init   bool
}

func (r *dtReplay) checkAndMark(seq uint64) bool {
	if seq == 0 {
		return false
	}
	if !r.init {
		r.init = true
		r.maxSeq = seq
		r.bits[0] = 1
		return true
	}
	if seq > r.maxSeq {
		shift := seq - r.maxSeq
		if shift >= 512 {
			r.bits = [8]uint64{}
		} else {
			r.shiftLeft(int(shift))
		}
		r.maxSeq = seq
		r.bits[0] |= 1
		return true
	}
	diff := r.maxSeq - seq
	if diff >= 512 {
		return false
	}
	w, b := int(diff/64), diff%64
	mask := uint64(1) << b
	if r.bits[w]&mask != 0 {
		return false
	}
	r.bits[w] |= mask
	return true
}

func (r *dtReplay) shiftLeft(n int) {
	words, bits := n/64, uint(n%64)
	var next [8]uint64
	for i := 7; i >= words; i-- {
		v := r.bits[i-words] << bits
		if bits > 0 && i-words-1 >= 0 {
			v |= r.bits[i-words-1] >> (64 - bits)
		}
		next[i] = v
	}
	r.bits = next
}

type dtHub struct {
	relay *relay
	conn  *net.UDPConn
	port  int

	allowLoopback bool
	mu            sync.RWMutex
	sessions      map[[16]byte]*dtSession
	closed        atomic.Bool
	httpClient    *http.Client
}

func startDirectHub(r *relay, port int) (*dtHub, error) {
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv6unspecified, Port: port})
	if err != nil {
		return nil, err
	}
	_ = conn.SetReadBuffer(4 * 1024 * 1024)
	_ = conn.SetWriteBuffer(4 * 1024 * 1024)
	actualPort := conn.LocalAddr().(*net.UDPAddr).Port
	hub := &dtHub{
		relay:    r,
		conn:     conn,
		port:     actualPort,
		sessions: make(map[[16]byte]*dtSession),
		httpClient: &http.Client{
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
			Transport: &http.Transport{
				Proxy:               nil,
				MaxIdleConnsPerHost: 16,
				IdleConnTimeout:     60 * time.Second,
			},
		},
	}
	go hub.readLoop()

	log.Printf("direct UDP listener ready on [::]:%d", actualPort)
	return hub, nil
}

func (hub *dtHub) close() {
	if hub.closed.Swap(true) {
		return
	}
	_ = hub.conn.Close()
	hub.mu.Lock()
	list := make([]*dtSession, 0, len(hub.sessions))
	for _, s := range hub.sessions {
		list = append(list, s)
	}
	hub.sessions = make(map[[16]byte]*dtSession)
	hub.mu.Unlock()
	for _, s := range list {
		s.close()
	}
}

func (hub *dtHub) localCandidates() []string {
	var out []string
	seen := map[string]bool{}
	add := func(ip netip.Addr) {
		ip = ip.Unmap()
		if !ip.IsGlobalUnicast() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || sharedSpace.Contains(ip) {
			return
		}
		s := net.JoinHostPort(ip.String(), strconv.Itoa(hub.port))
		if !seen[s] {
			seen[s] = true
			out = append(out, s)
		}
	}
	if ifaces, err := net.Interfaces(); err == nil {
		for _, iface := range ifaces {
			if iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagLoopback != 0 {
				continue
			}
			addrs, err := iface.Addrs()
			if err != nil {
				continue
			}
			for _, a := range addrs {
				var ip net.IP
				switch v := a.(type) {
				case *net.IPNet:
					ip = v.IP
				case *net.IPAddr:
					ip = v.IP
				}
				if ip != nil {
					if parsed, ok := netip.AddrFromSlice(ip); ok {
						add(parsed)
					}
				}
			}
		}
	}
	if len(out) > 8 {
		out = out[:8]
	}
	return out
}

func (hub *dtHub) readLoop() {
	buf := make([]byte, 2048)
	for {
		n, addr, err := hub.conn.ReadFromUDP(buf)
		if err != nil {
			if hub.closed.Load() {
				return
			}
			continue
		}
		data := buf[:n]
		if n < dtHeaderLen+dtTagLen+1 || data[0] != dtVersion || data[1] != dtDirC2S {
			continue
		}
		var sid [16]byte
		copy(sid[:], data[2:18])
		hub.mu.RLock()
		s := hub.sessions[sid]
		hub.mu.RUnlock()
		if s == nil {
			continue
		}
		s.handlePacket(data, addr)
	}
}

// While a phone tests the two directions, the established websocket still
// carries responses. A stop is ordered before any recovery reads on that socket.
func (p *peer) selectPath(action, sid string, seq int) {
	p.directMu.Lock()
	s := p.direct
	p.directMu.Unlock()
	if s == nil || !s.probing || base64.StdEncoding.EncodeToString(s.sid[:]) != sid {
		return
	}
	if action == "directPing" && seq > 0 {
		data, _ := json.Marshal(map[string]any{"type": "directPong", "sid": sid, "seq": seq})
		p.writeSocket(websocket.MessageText, data)
		return
	}
	if action == "directStop" {
		s.close()
		return
	}
	if action == "directUse" && s.isReady() {
		s.selected.Store(true)
	}
}

type directOffer struct {
	Probe   bool     `json:"probe"`
	Attempt int64    `json:"attempt"`
	Type    string   `json:"type"`
	Pub     string   `json:"pub"`
	Addrs   []string `json:"addrs"`
}

func (hub *dtHub) acceptOffer(p *peer, slot string, raw []byte) {
	var offer directOffer
	if json.Unmarshal(raw, &offer) != nil {
		return
	}
	if raw := offer.Pub; raw == "" {
		return
	}
	pubBytes, err := base64.StdEncoding.DecodeString(offer.Pub)
	if err != nil || len(pubBytes) != 65 || pubBytes[0] != 0x04 {
		return
	}
	phonePub, err := ecdh.P256().NewPublicKey(pubBytes)
	if err != nil {
		return
	}
	priv, err := ecdh.P256().GenerateKey(rand.Reader)
	if err != nil {
		return
	}
	shared, err := priv.ECDH(phonePub)
	if err != nil {
		return
	}
	var sid [16]byte
	if _, err := rand.Read(sid[:]); err != nil {
		return
	}
	c2sBlock, err := aes.NewCipher(dtHKDF(sid[:], shared, "nexus-direct-c2s-v1"))
	if err != nil {
		return
	}
	s2cBlock, err := aes.NewCipher(dtHKDF(sid[:], shared, "nexus-direct-s2c-v1"))
	if err != nil {
		return
	}
	c2sGCM, err := cipher.NewGCM(c2sBlock)
	if err != nil {
		return
	}
	s2cGCM, err := cipher.NewGCM(s2cBlock)
	if err != nil {
		return
	}
	var cands []*net.UDPAddr
	for _, rawAddr := range offer.Addrs {
		if len(cands) >= 8 {
			break
		}
		ap, err := netip.ParseAddrPort(rawAddr)
		if err != nil || ap.Port() == 0 {
			continue
		}
		ip := ap.Addr().Unmap()
		if !(hub.allowLoopback && ip.IsLoopback()) && (!ip.IsGlobalUnicast() || ip.IsPrivate() || ip.IsLinkLocalUnicast()) {
			continue
		}
		cands = append(cands, &net.UDPAddr{IP: net.IP(ip.AsSlice()), Port: int(ap.Port())})
	}
	s := newDTSession(hub, p, slot, sid, c2sGCM, s2cGCM, cands)
	s.probing = offer.Probe
	if old := p.swapDirect(s); old != nil {
		old.close()
	}
	hub.mu.Lock()
	hub.sessions[sid] = s
	hub.mu.Unlock()
	p.json(map[string]any{
		"type":    "directAnswer",
		"attempt": offer.Attempt,
		"sid":     base64.StdEncoding.EncodeToString(sid[:]),
		"pub":     base64.StdEncoding.EncodeToString(priv.PublicKey().Bytes()),
		"addrs":   hub.localCandidates(),
		"port":    hub.port,
		"chat":    upstreamURL() != nil,
		"compare": true,
	})
	go s.run()
}

type dtOutFrag struct {
	payload []byte
	acked   bool
	sentAt  time.Time
}

type dtOutMsg struct {
	lane    byte
	msgID   uint32
	frags   []dtOutFrag
	tries   int
	created time.Time
}

type dtInMsg struct {
	lane    byte
	msgID   uint32
	fragCnt int
	got     int
	frags   [][]byte
	lastAck time.Time
}

type dtFileTransfer struct {
	id          uint32
	request     string
	name        string
	size        int64
	totalChunks uint32
	tmpFile     *os.File
	memBuf      []byte
	closed      bool
	started     bool
	finished    bool // agent finished feeding all bytes
	fedBytes    int64
	cumIdx      uint32
	sent        map[uint32]time.Time
	acked       map[uint32]bool
	lastProg    time.Time
}

type dtSession struct {
	hub        *dtHub
	peer       *peer
	slot       string
	sid        [16]byte
	c2s        cipher.AEAD
	s2c        cipher.AEAD
	candidates []*net.UDPAddr

	writeSeq atomic.Uint64
	closed   atomic.Bool
	ready    atomic.Bool
	probing  bool
	selected atomic.Bool
	doneCh   chan struct{}

	mu         sync.Mutex
	replay     dtReplay
	remoteAddr *net.UDPAddr
	lastRecv   time.Time
	rtt        time.Duration
	rttLogged  bool

	nextOutID [3]uint32
	outMsgs   map[uint64]*dtOutMsg // key = (lane<<32)|msgID

	nextInID    [3]uint32
	inPartial   map[uint64]*dtInMsg
	inReady     map[uint64][]byte
	inDeliverAt map[uint64]time.Time

	nextFileID uint32
	filesByReq map[string]*dtFileTransfer
	filesByID  map[uint32]*dtFileTransfer

	httpCancels map[uint32]context.CancelFunc
}

func newDTSession(hub *dtHub, p *peer, slot string, sid [16]byte, c2s, s2c cipher.AEAD, cands []*net.UDPAddr) *dtSession {
	return &dtSession{
		hub:         hub,
		peer:        p,
		slot:        slot,
		sid:         sid,
		c2s:         c2s,
		s2c:         s2c,
		candidates:  cands,
		doneCh:      make(chan struct{}),
		rtt:         60 * time.Millisecond,
		outMsgs:     make(map[uint64]*dtOutMsg),
		inPartial:   make(map[uint64]*dtInMsg),
		inReady:     make(map[uint64][]byte),
		inDeliverAt: make(map[uint64]time.Time),
		filesByReq:  make(map[string]*dtFileTransfer),
		filesByID:   make(map[uint32]*dtFileTransfer),
		httpCancels: make(map[uint32]context.CancelFunc),
	}
}

func dtKey(lane byte, id uint32) uint64 { return (uint64(lane) << 32) | uint64(id) }

func (s *dtSession) isReady() bool {
	return !s.closed.Load() && s.ready.Load()
}

func (s *dtSession) close() {
	if s.closed.Swap(true) {
		return
	}
	s.ready.Store(false)
	close(s.doneCh)
	s.hub.mu.Lock()
	if cur := s.hub.sessions[s.sid]; cur == s {
		delete(s.hub.sessions, s.sid)
	}
	s.hub.mu.Unlock()
	s.peer.clearDirect(s)
	s.mu.Lock()
	files := make([]*dtFileTransfer, 0, len(s.filesByID))
	for _, ft := range s.filesByID {
		files = append(files, ft)
	}
	s.filesByID = map[uint32]*dtFileTransfer{}
	s.filesByReq = map[string]*dtFileTransfer{}
	cancels := make([]context.CancelFunc, 0, len(s.httpCancels))
	for _, fn := range s.httpCancels {
		cancels = append(cancels, fn)
	}
	s.httpCancels = map[uint32]context.CancelFunc{}
	s.outMsgs = map[uint64]*dtOutMsg{}
	s.mu.Unlock()
	for _, ft := range files {
		ft.close()
	}
	for _, fn := range cancels {
		fn()
	}
}

func (ft *dtFileTransfer) close() {
	if ft.closed {
		return
	}
	ft.closed = true
	if ft.tmpFile != nil {
		name := ft.tmpFile.Name()
		_ = ft.tmpFile.Close()
		_ = os.Remove(name)
		ft.tmpFile = nil
	}
	ft.memBuf = nil
}

func (s *dtSession) encryptAndSend(to *net.UDPAddr, plaintext []byte) {
	if to == nil || s.closed.Load() {
		return
	}
	seq := s.writeSeq.Add(1)
	var header [dtHeaderLen]byte
	header[0] = dtVersion
	header[1] = dtDirS2C
	copy(header[2:18], s.sid[:])
	binary.BigEndian.PutUint64(header[18:26], seq)
	var nonce [12]byte
	nonce[0] = dtDirS2C
	binary.BigEndian.PutUint64(nonce[4:12], seq)
	pkt := make([]byte, dtHeaderLen, dtHeaderLen+len(plaintext)+dtTagLen)
	copy(pkt, header[:])
	pkt = s.s2c.Seal(pkt, nonce[:], plaintext, header[:])
	_, _ = s.hub.conn.WriteToUDP(pkt, to)
}

func (s *dtSession) sendPunch(to *net.UDPAddr) {
	var p [9]byte
	p[0] = dtTypePunch
	binary.BigEndian.PutUint64(p[1:9], uint64(time.Now().UnixNano()))
	s.encryptAndSend(to, p[:])
}

func (s *dtSession) run() {
	start := time.Now()
	punchTicker := time.NewTicker(150 * time.Millisecond)
	retransTicker := time.NewTicker(15 * time.Millisecond)
	keepTicker := time.NewTicker(10 * time.Second)
	defer punchTicker.Stop()
	defer retransTicker.Stop()
	defer keepTicker.Stop()
	// Fire initial punch burst immediately.
	for _, c := range s.candidates {
		s.sendPunch(c)
	}
	for {
		select {
		case <-s.doneCh:
			return
		case <-punchTicker.C:
			if s.ready.Load() {
				continue
			}
			if time.Since(start) > 12*time.Second {
				s.close()
				return
			}
			for _, c := range s.candidates {
				s.sendPunch(c)
			}
		case <-keepTicker.C:
			s.mu.Lock()
			addr := s.remoteAddr
			last := s.lastRecv
			ready := s.ready.Load()
			s.mu.Unlock()
			if (ready && time.Since(last) > dtIdleTimeout) || (s.probing && !s.selected.Load() && time.Since(start) > 15*time.Second) {
				s.close()
				return
			}
			if ready && addr != nil {
				var p [9]byte
				p[0] = dtTypeKeepalive
				binary.BigEndian.PutUint64(p[1:9], uint64(time.Now().UnixNano()))
				s.encryptAndSend(addr, p[:])
			}
		case <-retransTicker.C:
			s.tick()
		}
	}
}

func (s *dtSession) tick() {
	now := time.Now()
	var toSend []struct {
		to   *net.UDPAddr
		data []byte
	}
	var deliver [][]byte
	var deliverLanes []byte
	dead := false

	s.mu.Lock()
	addr := s.remoteAddr
	if addr == nil {
		s.mu.Unlock()
		return
	}
	rto := max(120*time.Millisecond, min(1200*time.Millisecond, s.rtt*3))
	for k, m := range s.outMsgs {
		allAcked := true
		needRetry := false
		for i := range m.frags {
			if m.frags[i].acked {
				continue
			}
			allAcked = false
			if m.frags[i].sentAt.IsZero() || now.Sub(m.frags[i].sentAt) >= rto {
				needRetry = true
				m.frags[i].sentAt = now
				toSend = append(toSend, struct {
					to   *net.UDPAddr
					data []byte
				}{addr, m.frags[i].payload})
			}
		}
		if allAcked {
			delete(s.outMsgs, k)
		} else if needRetry {
			m.tries++
			if m.tries > 10 && m.lane == dtLaneCtrl && now.Sub(m.created) >= 3*time.Second {
				dead = true
				break
			}
		}
	}
	// Check stalled partial inbound messages -> send selective ACK for missing frags.
	for _, im := range s.inPartial {
		if now.Sub(im.lastAck) >= 40*time.Millisecond {
			im.lastAck = now
			toSend = append(toSend, struct {
				to   *net.UDPAddr
				data []byte
			}{addr, buildMsgAck(im.lane, im.msgID, im.fragCnt, im.frags)})
		}
	}
	// Advance ordered delivery across all lanes (control, file metadata, HTTP/SSE).
	for lane := byte(0); lane < 3; lane++ {
		for {
			nextID := s.nextInID[lane] + 1
			k := dtKey(lane, nextID)
			if data, ok := s.inReady[k]; ok {
				delete(s.inReady, k)
				delete(s.inDeliverAt, k)
				s.nextInID[lane] = nextID
				deliver = append(deliver, data)
				deliverLanes = append(deliverLanes, lane)
				continue
			}
			break
		}
	}
	// Pump active file transfers (sliding window = 256 chunks).
	for id, ft := range s.filesByID {
		if !ft.started || ft.closed {
			continue
		}
		if now.Sub(ft.lastProg) > 45*time.Second {
			req := ft.request
			ft.close()
			delete(s.filesByID, id)
			delete(s.filesByReq, req)
			s.sendCtrlMsgLocked(dtLaneFile, mustJSON(map[string]any{"op": "error", "request": req, "error": "直连下载超时"}), &toSend, addr)
			continue
		}
		fileRto := max(90*time.Millisecond, min(900*time.Millisecond, s.rtt*2+40*time.Millisecond))
		sentCount := 0
		availChunks := uint32(ft.fedBytes / dtMaxFileChunk)
		if ft.finished {
			availChunks = ft.totalChunks
		}
		limit := ft.cumIdx + dtFileWindow
		if limit > availChunks {
			limit = availChunks
		}
		for idx := ft.cumIdx; idx < limit && sentCount < 160; idx++ {
			if ft.acked[idx] {
				continue
			}
			last, ok := ft.sent[idx]
			if !ok || now.Sub(last) >= fileRto {
				chunk := ft.readChunk(idx)
				if chunk == nil {
					continue
				}
				pkt := make([]byte, 13+len(chunk))
				pkt[0] = dtTypeFileData
				binary.BigEndian.PutUint32(pkt[1:5], ft.id)
				binary.BigEndian.PutUint32(pkt[5:9], idx)
				binary.BigEndian.PutUint32(pkt[9:13], ft.totalChunks)
				copy(pkt[13:], chunk)
				ft.sent[idx] = now
				toSend = append(toSend, struct {
					to   *net.UDPAddr
					data []byte
				}{addr, pkt})
				sentCount++
			}
		}
	}
	s.mu.Unlock()

	if dead {
		report := s.probing && s.selected.Load()
		s.close()
		if report {
			s.peer.json(map[string]any{"type": "directLost", "sid": base64.StdEncoding.EncodeToString(s.sid[:])})
		}
		return
	}
	for _, item := range toSend {
		s.encryptAndSend(item.to, item.data)
	}
	for i, msg := range deliver {
		s.deliver(deliverLanes[i], msg)
	}
}

func (ft *dtFileTransfer) readChunk(idx uint32) []byte {
	off := int64(idx) * dtMaxFileChunk
	if off >= ft.size {
		return nil
	}
	ln := int(min(int64(dtMaxFileChunk), ft.size-off))
	if ft.tmpFile != nil {
		buf := make([]byte, ln)
		n, err := ft.tmpFile.ReadAt(buf, off)
		if n != ln && err != io.EOF {
			return nil
		}
		return buf[:n]
	}
	if off+int64(ln) > int64(len(ft.memBuf)) {
		return nil
	}
	return ft.memBuf[off : off+int64(ln)]
}

func buildMsgAck(lane byte, msgID uint32, fragCnt int, frags [][]byte) []byte {
	var missing []uint16
	for i := 0; i < fragCnt && len(missing) < 32; i++ {
		if frags[i] == nil {
			missing = append(missing, uint16(i))
		}
	}
	pkt := make([]byte, 9+2*len(missing))
	pkt[0] = dtTypeMsgAck
	pkt[1] = lane
	binary.BigEndian.PutUint32(pkt[2:6], msgID)
	binary.BigEndian.PutUint16(pkt[6:8], uint16(fragCnt))
	pkt[8] = byte(len(missing))
	for i, m := range missing {
		binary.BigEndian.PutUint16(pkt[9+2*i:11+2*i], m)
	}
	return pkt
}

func mustJSON(v any) []byte {
	b, _ := json.Marshal(v)
	return b
}

func (s *dtSession) sendMsg(lane byte, payload []byte) bool {
	if s.closed.Load() || !s.ready.Load() {
		return false
	}
	var toSend []struct {
		to   *net.UDPAddr
		data []byte
	}
	s.mu.Lock()
	addr := s.remoteAddr
	if addr == nil || len(s.outMsgs) > 512 {
		s.mu.Unlock()
		return false
	}
	s.sendCtrlMsgLocked(lane, payload, &toSend, addr)
	s.mu.Unlock()
	for _, item := range toSend {
		s.encryptAndSend(item.to, item.data)
	}
	return true
}

func (s *dtSession) sendCtrlMsgLocked(lane byte, payload []byte, toSend *[]struct {
	to   *net.UDPAddr
	data []byte
}, addr *net.UDPAddr) {
	fragCnt := (len(payload) + dtMaxFrag - 1) / dtMaxFrag
	if fragCnt == 0 {
		fragCnt = 1
	}
	if fragCnt > dtMaxFrags {
		return
	}
	s.nextOutID[lane]++
	msgID := s.nextOutID[lane]
	now := time.Now()
	m := &dtOutMsg{lane: lane, msgID: msgID, frags: make([]dtOutFrag, fragCnt), created: now}
	for i := 0; i < fragCnt; i++ {
		lo := i * dtMaxFrag
		hi := min(lo+dtMaxFrag, len(payload))
		pkt := make([]byte, 10+(hi-lo))
		pkt[0] = dtTypeMsgFrag
		pkt[1] = lane
		binary.BigEndian.PutUint32(pkt[2:6], msgID)
		binary.BigEndian.PutUint16(pkt[6:8], uint16(i))
		binary.BigEndian.PutUint16(pkt[8:10], uint16(fragCnt))
		copy(pkt[10:], payload[lo:hi])
		m.frags[i] = dtOutFrag{payload: pkt, sentAt: now}
		*toSend = append(*toSend, struct {
			to   *net.UDPAddr
			data []byte
		}{addr, pkt})
	}
	s.outMsgs[dtKey(lane, msgID)] = m
}

func (s *dtSession) handlePacket(raw []byte, addr *net.UDPAddr) {
	var nonce [12]byte
	nonce[0] = dtDirC2S
	copy(nonce[4:12], raw[18:26])
	plain, err := s.c2s.Open(nil, nonce[:], raw[dtHeaderLen:], raw[:dtHeaderLen])
	if err != nil || len(plain) < 1 {
		return
	}
	seq := binary.BigEndian.Uint64(raw[18:26])
	now := time.Now()
	var acks [][]byte
	var deliver [][]byte
	var deliverLanes []byte
	becomeReady := false
	logRTT := false

	s.mu.Lock()
	if s.closed.Load() || !s.replay.checkAndMark(seq) {
		s.mu.Unlock()
		return
	}
	// Migrate peer endpoint cleanly (supports roaming IPv6/IPv4).
	s.remoteAddr = &net.UDPAddr{IP: append(net.IP(nil), addr.IP...), Port: addr.Port, Zone: addr.Zone}
	s.lastRecv = now
	ptype := plain[0]
	switch ptype {
	case dtTypePunch:
		if len(plain) == 9 {
			var ack [9]byte
			ack[0] = dtTypePunchAck
			copy(ack[1:9], plain[1:9])
			acks = append(acks, ack[:])
			if !s.ready.Load() {
				s.ready.Store(true)
				becomeReady = true
			}
		}
	case dtTypePunchAck:
		if len(plain) == 9 {
			sent := int64(binary.BigEndian.Uint64(plain[1:9]))
			if diff := now.UnixNano() - sent; diff > 0 && diff < int64(5*time.Second) {
				s.rtt = time.Duration(diff)
				if !s.rttLogged {
					s.rttLogged = true
					logRTT = true
				}
			}
			if !s.ready.Load() {
				s.ready.Store(true)
				becomeReady = true
			}
		}
	case dtTypeKeepalive:
		if len(plain) == 9 {
			var ack [9]byte
			ack[0] = dtTypeKeepAck
			copy(ack[1:9], plain[1:9])
			acks = append(acks, ack[:])
		}
	case dtTypeKeepAck:
		if len(plain) == 9 {
			sent := int64(binary.BigEndian.Uint64(plain[1:9]))
			if diff := now.UnixNano() - sent; diff > 0 && diff < int64(5*time.Second) {
				s.rtt = (s.rtt*3 + time.Duration(diff)) / 4
			}
		}
	case dtTypeMsgFrag:
		if len(plain) >= 10 {
			lane := plain[1]
			msgID := binary.BigEndian.Uint32(plain[2:6])
			fragIdx := int(binary.BigEndian.Uint16(plain[6:8]))
			fragCnt := int(binary.BigEndian.Uint16(plain[8:10]))
			if lane <= 2 && fragCnt >= 1 && fragCnt <= dtMaxFrags && fragIdx < fragCnt && msgID > 0 {
				if msgID <= s.nextInID[lane] {
					var okAck [9]byte
					okAck[0] = dtTypeMsgAck
					okAck[1] = lane
					binary.BigEndian.PutUint32(okAck[2:6], msgID)
					binary.BigEndian.PutUint16(okAck[6:8], uint16(fragCnt))
					acks = append(acks, okAck[:])
				} else {
					k := dtKey(lane, msgID)
					if _, done := s.inReady[k]; done {
						var okAck [9]byte
						okAck[0] = dtTypeMsgAck
						okAck[1] = lane
						binary.BigEndian.PutUint32(okAck[2:6], msgID)
						binary.BigEndian.PutUint16(okAck[6:8], uint16(fragCnt))
						acks = append(acks, okAck[:])
					} else {
						im := s.inPartial[k]
						if im == nil {
							if len(s.inPartial) >= 64 {
								break
							}
							im = &dtInMsg{lane: lane, msgID: msgID, fragCnt: fragCnt, frags: make([][]byte, fragCnt), lastAck: now}
							s.inPartial[k] = im
						}
						if im.fragCnt == fragCnt && im.frags[fragIdx] == nil {
							im.frags[fragIdx] = append([]byte(nil), plain[10:]...)
							im.got++
						}
						if im.got == im.fragCnt {
							var full bytes.Buffer
							for _, f := range im.frags {
								full.Write(f)
							}
							delete(s.inPartial, k)
							var okAck [9]byte
							okAck[0] = dtTypeMsgAck
							okAck[1] = lane
							binary.BigEndian.PutUint32(okAck[2:6], msgID)
							binary.BigEndian.PutUint16(okAck[6:8], uint16(fragCnt))
							acks = append(acks, okAck[:])
							s.inReady[k] = full.Bytes()
							s.inDeliverAt[k] = now
							for {
								nextID := s.nextInID[lane] + 1
								nk := dtKey(lane, nextID)
								if data, ok := s.inReady[nk]; ok {
									delete(s.inReady, nk)
									delete(s.inDeliverAt, nk)
									s.nextInID[lane] = nextID
									deliver = append(deliver, data)
									deliverLanes = append(deliverLanes, lane)
								} else {
									break
								}
							}
						}
					}
				}
			}
		}
	case dtTypeMsgAck:
		if len(plain) >= 9 {
			lane := plain[1]
			msgID := binary.BigEndian.Uint32(plain[2:6])
			missingCnt := int(plain[8])
			if m := s.outMsgs[dtKey(lane, msgID)]; m != nil && len(plain) >= 9+2*missingCnt {
				if missingCnt == 0 {
					delete(s.outMsgs, dtKey(lane, msgID))
				} else {
					miss := map[int]bool{}
					for i := 0; i < missingCnt; i++ {
						idx := int(binary.BigEndian.Uint16(plain[9+2*i : 11+2*i]))
						miss[idx] = true
						if idx < len(m.frags) && !m.frags[idx].acked {
							m.frags[idx].sentAt = now
							acks = append(acks, m.frags[idx].payload)
						}
					}
					// At most 32 holes fit in one report. Later fragments are
					// unknown, not acknowledged. Otherwise a large photo with
					// >32 losses can permanently stall this ordered lane.
					end := len(m.frags)
					if missingCnt >= 32 {
						end = min(end, int(binary.BigEndian.Uint16(plain[7+2*missingCnt:9+2*missingCnt]))+1)
					}
					for i := 0; i < end; i++ {
						if !miss[i] {
							m.frags[i].acked = true
						}
					}
				}
			}
		}
	case dtTypeFileAck:
		if len(plain) == 41 {
			fileID := binary.BigEndian.Uint32(plain[1:5])
			cum := binary.BigEndian.Uint32(plain[5:9])
			if ft := s.filesByID[fileID]; ft != nil {
				if cum > ft.totalChunks {
					cum = ft.totalChunks
				}
				if cum > ft.cumIdx {
					for i := ft.cumIdx; i < cum; i++ {
						delete(ft.sent, i)
						delete(ft.acked, i)
					}
					ft.cumIdx = cum
					ft.lastProg = now
				}
				for w := 0; w < 4; w++ {
					word := binary.BigEndian.Uint64(plain[9+8*w : 17+8*w])
					for b := 0; b < 64; b++ {
						if word&(uint64(1)<<uint(b)) != 0 {
							idx := cum + 1 + uint32(w*64+b)
							ft.acked[idx] = true
							delete(ft.sent, idx)
						}
					}
				}
				if ft.finished && ft.cumIdx >= ft.totalChunks {
					req := ft.request
					ft.close()
					delete(s.filesByID, fileID)
					delete(s.filesByReq, req)
				}
			}
		}
	}
	measuredRTT := s.rtt.Round(time.Millisecond)
	target := s.remoteAddr
	s.mu.Unlock()

	for _, a := range acks {
		s.encryptAndSend(target, a)
	}
	if logRTT {
		log.Printf("direct session rtt=%s", measuredRTT)
	}
	if becomeReady {
		log.Print("direct session ready")
		s.sendPunch(target)
	}
	for i, msg := range deliver {
		s.deliver(deliverLanes[i], msg)
	}
}

func (s *dtSession) deliver(lane byte, data []byte) {
	if s.closed.Load() {
		return
	}
	if !s.hub.relay.isSlotStillValid(s.slot) {
		s.close()
		return
	}
	switch lane {
	case dtLaneCtrl:
		s.hub.relay.handlePhoneMessage(s.peer, s.slot, data)
	case dtLaneHTTP:
		s.handleHTTP(data)
	}
}

func (s *dtSession) feedFileChunk(raw []byte) bool {
	if !s.isReady() {
		return false
	}
	var env struct {
		Payload struct {
			Type    string `json:"type"`
			Request string `json:"request"`
			Name    string `json:"name"`
			Size    int64  `json:"size"`
			Offset  int64  `json:"offset"`
			Data    string `json:"data"`
			Error   string `json:"error"`
		} `json:"payload"`
	}
	if json.Unmarshal(raw, &env) != nil || env.Payload.Type != "fileChunk" || env.Payload.Request == "" {
		return false
	}
	p := env.Payload
	if p.Error != "" {
		s.mu.Lock()
		if ft := s.filesByReq[p.Request]; ft != nil {
			ft.close()
			delete(s.filesByID, ft.id)
			delete(s.filesByReq, p.Request)
		}
		s.mu.Unlock()
		return s.sendMsg(dtLaneFile, mustJSON(map[string]any{"op": "error", "request": p.Request, "error": p.Error}))
	}
	if p.Size < 0 || p.Size > dtMaxFileSize || p.Offset < 0 || p.Offset > p.Size {
		return false
	}
	chunk, err := base64.StdEncoding.DecodeString(p.Data)
	if err != nil || p.Offset+int64(len(chunk)) > p.Size {
		return false
	}
	var startMsg []byte
	var emptyDone bool
	s.mu.Lock()
	ft := s.filesByReq[p.Request]
	if ft == nil {
		if p.Offset != 0 || p.Name == "" || strings.ContainsAny(p.Name, "/\\") {
			s.mu.Unlock()
			return false
		}
		s.nextFileID++
		totalChunks := uint32((p.Size + dtMaxFileChunk - 1) / dtMaxFileChunk)
		ft = &dtFileTransfer{
			id:          s.nextFileID,
			request:     p.Request,
			name:        p.Name,
			size:        p.Size,
			totalChunks: totalChunks,
			sent:        make(map[uint32]time.Time),
			acked:       make(map[uint32]bool),
			lastProg:    time.Now(),
		}
		if p.Size > 2*1024*1024 {
			f, err := os.CreateTemp("", "nexus-dl-*")
			if err != nil {
				s.mu.Unlock()
				return false
			}
			ft.tmpFile = f
		} else {
			ft.memBuf = make([]byte, p.Size)
		}
		ft.started = true
		s.filesByReq[p.Request] = ft
		s.filesByID[ft.id] = ft
		startMsg = mustJSON(map[string]any{
			"op":      "start",
			"request": ft.request,
			"fileId":  ft.id,
			"name":    ft.name,
			"size":    ft.size,
			"chunks":  ft.totalChunks,
		})
	}
	if ft.size != p.Size || p.Offset != ft.fedBytes {
		s.mu.Unlock()
		return false
	}
	if len(chunk) > 0 {
		if ft.tmpFile != nil {
			if _, err := ft.tmpFile.WriteAt(chunk, p.Offset); err != nil {
				ft.close()
				delete(s.filesByID, ft.id)
				delete(s.filesByReq, p.Request)
				s.mu.Unlock()
				return false
			}
		} else {
			copy(ft.memBuf[p.Offset:], chunk)
		}
	}
	ft.fedBytes += int64(len(chunk))
	ft.lastProg = time.Now()
	if ft.fedBytes == ft.size {
		ft.finished = true
		if ft.totalChunks == 0 {
			emptyDone = true
			ft.close()
			delete(s.filesByID, ft.id)
			delete(s.filesByReq, p.Request)
		}
	}
	s.mu.Unlock()
	if startMsg != nil {
		s.sendMsg(dtLaneFile, startMsg)
	}
	_ = emptyDone
	return true
}

func (s *dtSession) handleHTTP(raw []byte) {
	var msg struct {
		ID      uint32            `json:"id"`
		Op      string            `json:"op"`
		Method  string            `json:"method"`
		Path    string            `json:"path"`
		Headers map[string]string `json:"headers"`
		Body    string            `json:"body"`
	}
	if json.Unmarshal(raw, &msg) != nil || msg.ID == 0 {
		return
	}
	if msg.Op == "cancel" {
		s.mu.Lock()
		if cancel := s.httpCancels[msg.ID]; cancel != nil {
			cancel()
			delete(s.httpCancels, msg.ID)
		}
		s.mu.Unlock()
		return
	}
	if msg.Op != "req" {
		return
	}
	if !modelOperation(msg.Method, msg.Path) {
		s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "disallowed route", "connected": false}))
		return
	}
	if len(msg.Body) > 4*1024*1024 {
		s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "body too large", "connected": false}))
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 155*time.Second)
	s.mu.Lock()
	if len(s.httpCancels) >= 8 {
		s.mu.Unlock()
		cancel()
		s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "too many requests", "connected": false}))
		return
	}
	s.httpCancels[msg.ID] = cancel
	s.mu.Unlock()
	go func() {
		defer func() {
			cancel()
			s.mu.Lock()
			delete(s.httpCancels, msg.ID)
			s.mu.Unlock()
		}()
		up := upstreamURL()
		if up == nil {
			s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "no upstream configured", "connected": false}))
			return
		}
		target := up.String() + msg.Path
		var bodyReader io.Reader
		if msg.Method == "POST" {
			bodyReader = strings.NewReader(msg.Body)
		}
		req, err := http.NewRequestWithContext(ctx, msg.Method, target, bodyReader)
		if err != nil {
			s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "bad request", "connected": false}))
			return
		}
		for _, k := range []string{"Authorization", "Content-Type", "Accept"} {
			if v := msg.Headers[k]; v != "" {
				req.Header.Set(k, v)
			}
		}
		req.Header.Set("Accept-Encoding", "identity")
		resp, err := s.hub.httpClient.Do(req)
		if err != nil {
			s.sendMsg(dtLaneHTTP, mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "upstream unavailable", "connected": false}))
			return
		}
		defer resp.Body.Close()
		sendWait := func(payload []byte) bool {
			deadline := time.Now().Add(8 * time.Second)
			for {
				if ctx.Err() != nil || s.closed.Load() || !s.ready.Load() {
					return false
				}
				if s.sendMsg(dtLaneHTTP, payload) {
					return true
				}
				if time.Now().After(deadline) {
					return false
				}
				time.Sleep(20 * time.Millisecond)
			}
		}
		if !sendWait(mustJSON(map[string]any{
			"id":         msg.ID,
			"op":         "res",
			"status":     resp.StatusCode,
			"retryAfter": resp.Header.Get("Retry-After"),
		})) {
			return
		}
		buf := make([]byte, 8192)
		var carry []byte
		for {
			n, err := resp.Body.Read(buf)
			if n > 0 {
				chunk := append(carry, buf[:n]...)
				carry = nil
				validEnd := len(chunk)
				if err == nil {
					for i := 1; i <= 3 && i <= validEnd; i++ {
						if utf8.RuneStart(chunk[validEnd-i]) {
							if !utf8.FullRune(chunk[validEnd-i:]) {
								validEnd -= i
								carry = append([]byte(nil), chunk[validEnd:]...)
							}
							break
						}
					}
				}
				if validEnd > 0 && !sendWait(mustJSON(map[string]any{"id": msg.ID, "op": "data", "chunk": string(chunk[:validEnd])})) {
					return
				}
			}
			if err != nil {
				if len(carry) > 0 {
					_ = sendWait(mustJSON(map[string]any{"id": msg.ID, "op": "data", "chunk": string(carry)}))
				}
				if errors.Is(err, io.EOF) {
					_ = sendWait(mustJSON(map[string]any{"id": msg.ID, "op": "end"}))
				} else {
					_ = sendWait(mustJSON(map[string]any{"id": msg.ID, "op": "err", "message": "stream interrupted", "connected": true}))
				}
				return
			}
		}
	}()
}
