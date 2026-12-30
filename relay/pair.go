package main

import (
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"

	"fmt"
	"io"
	"log"
	"math/big"
	"net/http"
	"os"
	"time"
)

type pairing struct {
	admin, path, code, mac string
	slots                  []string
	expires                time.Time
	attempts               int
	issuingMac             bool
}

func (h *relay) loadPairing() {
	h.admin = os.Getenv("NEXUS_DESKTOP_TOKEN")
	if h.admin == "" {
		return
	}
	if len(h.admin) < 43 {
		log.Fatal("invalid desktop credential")
	}
	h.path = os.Getenv("NEXUS_PAIR_FILE")
	if h.path == "" {
		log.Fatal("missing pairing file path")
	}
	data, err := os.ReadFile(h.path)
	if err != nil && !os.IsNotExist(err) {
		log.Fatal(err)
	}
	if len(data) == 32 {
		h.slots = []string{hex.EncodeToString(data)}
	} else if len(data) > 0 && json.Unmarshal(data, &h.slots) != nil {
		log.Fatal("invalid phone list")
	}
	for _, digest := range h.slots {
		if b, e := hex.DecodeString(digest); e != nil || len(b) != sha256.Size {
			log.Fatal("invalid pairing digest")
		}
	}
	if key, err := os.ReadFile(h.path + ".mac"); err == nil {
		h.mac = string(key)
	}
}

func authHash(r *http.Request) string {
	sum := sha256.Sum256([]byte(r.Header.Get("Authorization")))
	return hex.EncodeToString(sum[:])
}
func (h *relay) phoneSlot(r *http.Request) string {
	hash := authHash(r)
	for _, v := range h.slots {
		if len(v) == 64 && subtle.ConstantTimeCompare([]byte(v), []byte(hash)) == 1 {
			return v[:16]
		}
	}
	return ""
}
func (h *relay) matchMac(r *http.Request) bool {
	return h.mac != "" && subtle.ConstantTimeCompare([]byte(authHash(r)), []byte(h.mac)) == 1
}
func (h *relay) matchesPhone(r *http.Request) bool { return h.phoneSlot(r) != "" }
func (h *relay) isSlotStillValid(slot string) bool {
	if slot == "usb" {
		return true
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	for _, v := range h.slots {
		if len(v) == 64 && v[:16] == slot {
			return true
		}
	}
	return false
}
func saveFile(path string, data []byte) bool {
	return os.WriteFile(path+".new", data, 0600) == nil && os.Rename(path+".new", path) == nil
}
func (h *relay) desktop(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	h.mu.Lock()
	defer h.mu.Unlock()
	statusOnly := r.URL.Query().Get("action") == "status" && h.matchMac(r)
	if len(r.Header.Values("Origin")) != 0 || len(r.Header.Values("Authorization")) != 1 || (!statusOnly && subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+h.admin)) != 1) {
		w.WriteHeader(401)
		return
	}
	result := map[string]any{}
	switch r.URL.Query().Get("action") {
	case "issue", "mac":
		h.issuingMac = r.URL.Query().Get("action") == "mac"
		n, err := rand.Int(rand.Reader, big.NewInt(1000000000000))
		if err != nil {
			w.WriteHeader(500)
			return
		}
		h.code = fmt.Sprintf("%012d", n)
		h.expires = time.Now().Add(2 * time.Minute)
		h.attempts = 5
		result["code"] = h.code
	case "revoke":
		if !saveFile(h.path, []byte("[]")) {
			w.WriteHeader(500)
			return
		}
		h.slots = nil
		h.code = ""
		for id, p := range h.phones {
			if id != "usb" {
				p.closeDirect()
				p.conn.CloseNow()
			}
		}
	case "status":
	default:
		w.WriteHeader(400)
		return
	}
	online := map[string]bool{}
	for id := range h.keys {
		online[id] = h.clients[id] != nil
	}
	online[""] = h.phones["usb"] != nil
	for i, v := range h.slots {
		online[fmt.Sprintf("Android · %d", i+2)] = h.phones[v[:16]] != nil
	}
	if h.mac != "" {
		online["mac"] = h.clients["mac"] != nil
	}
	result["online"] = online
	if r.URL.Query().Get("action") == "status" {
		result["quota"] = snapshot()
	}
	result["paired"] = len(h.slots) > 0
	result["pending"] = h.code != "" && time.Now().Before(h.expires)
	json.NewEncoder(w).Encode(result)
}

func (h *relay) redeem(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 12))
	if err != nil || len(body) != 12 || r.Header.Get("Origin") != "" {
		w.WriteHeader(400)
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.issuingMac != (r.URL.Query().Get("device") == "mac") || h.code == "" || time.Now().After(h.expires) || subtle.ConstantTimeCompare(body, []byte(h.code)) != 1 {
		if h.attempts > 0 {
			h.attempts--
			if h.attempts == 0 {
				h.code = ""
			}
		}
		w.WriteHeader(403)
		return
	}
	h.code = ""
	token := rand.Text() + rand.Text()
	digest := sha256.Sum256([]byte("Bearer " + token))
	hash := hex.EncodeToString(digest[:])
	if h.issuingMac {
		if !saveFile(h.path+".mac", []byte(hash)) {
			w.WriteHeader(500)
			return
		}
		h.mac = hash
		if p := h.clients["mac"]; p != nil {
			p.conn.CloseNow()
		}
		h.publish()
	} else {
		next := append(h.slots, hash)
		data, _ := json.Marshal(next)
		if !saveFile(h.path, data) {
			w.WriteHeader(500)
			return
		}
		h.slots = next
	}
	io.WriteString(w, token)
}
