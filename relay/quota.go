package main

import (
	"crypto/subtle"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

// Only the separately generated anonymous snapshot may leave this host.
func snapshot() json.RawMessage {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	data, err := os.ReadFile(filepath.Join(home, ".local/state/org.nexus/quota.json"))
	if err != nil || len(data) > 256*1024 {
		return nil
	}
	var meta struct {
		Version int
		Fetched time.Time
	}
	if json.Unmarshal(data, &meta) != nil || meta.Version != 1 || time.Since(meta.Fetched) > 3*time.Minute || time.Until(meta.Fetched) > time.Minute {
		return nil
	}
	return data
}

func (h *relay) authorizedPhone(r *http.Request) bool {
	h.mu.Lock()
	usb := h.keys[""]
	allowed := h.matchesPhone(r) || (usb != "" && subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+usb)) == 1)
	h.mu.Unlock()
	return allowed && len(r.Header.Values("Authorization")) == 1 && len(r.Header.Values("Origin")) <= 1 && r.Header.Get("Origin") == ""
}

func (h *relay) quota(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	if !h.authorizedPhone(r) {
		w.WriteHeader(401)
		return
	}
	data := snapshot()
	if data == nil {
		w.WriteHeader(503)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write(data)
}
