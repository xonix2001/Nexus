package main

import (
	"context"
	"encoding/json"
	"github.com/coder/websocket"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestQuota(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	dir := filepath.Join(home, ".local/state/org.nexus")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	put := func(stamp time.Time) {
		raw, _ := json.Marshal(map[string]any{"version": 1, "fetched": stamp, "total": 3})
		if err := os.WriteFile(filepath.Join(dir, "quota.json"), raw, 0600); err != nil {
			t.Fatal(err)
		}
	}
	h := newRelay(map[string]string{"": "usb", "default": "pc"})
	h.admin = "admin"
	header := func(key string) http.Header { return http.Header{"Authorization": []string{"Bearer " + key}} }
	hash := func(key string) string { return authHash(&http.Request{Header: header(key)}) }
	h.slots = []string{hash("paired")}
	h.mac = hash("mac")
	check := func(key, origin string, code int) {
		req := httptest.NewRequest("GET", "/quota", nil)
		req.Header = header(key)
		req.Header.Set("Origin", origin)
		w := httptest.NewRecorder()
		h.quota(w, req)
		if w.Code != code || w.Header().Get("Cache-Control") != "no-store" || (code == 200) != strings.Contains(w.Body.String(), `"total":3`) {
			t.Fatalf("quota status %v", w.Code)
		}
	}
	check("usb", "", 503)
	put(time.Now().Add(-4 * time.Minute))
	check("paired", "", 503)
	put(time.Now())
	check("paired", "", 200)
	check("usb", "", 200)
	check("paired", "https://other.example", 401)
	check("pc", "", 401)
	check("", "", 401)
	for _, key := range []string{"admin", "mac"} {
		req := httptest.NewRequest("POST", "/desktop?action=status", nil)
		req.Header = header(key)
		w := httptest.NewRecorder()
		h.desktop(w, req)
		if !strings.Contains(w.Body.String(), `"total":3`) {
			t.Fatal("missing desktop quota")
		}
	}
	srv := httptest.NewServer(h)
	defer srv.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	c, _, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(srv.URL, "http")+"/ws?v=2", &websocket.DialOptions{HTTPHeader: header("paired")})
	if err != nil {
		t.Fatal(err)
	}
	defer c.CloseNow()
	if _, _, err = c.Read(ctx); err != nil {
		t.Fatal(err)
	}
	if err = c.Write(ctx, websocket.MessageText, []byte(`{"type":"quota"}`)); err != nil {
		t.Fatal(err)
	}
	_, data, err := c.Read(ctx)
	if err != nil || !strings.Contains(string(data), `"total":3`) {
		t.Fatal("missing phone quota", err)
	}
	h.mu.Lock()
	h.slots = nil
	h.mu.Unlock()
	check("paired", "", 401)
}
