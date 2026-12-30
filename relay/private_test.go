package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func TestPrivateRoutesAndLockPublic(t *testing.T) {
	h := newRelay(map[string]string{"": "test-phone", "default": "test-agent"})
	h.admin = strings.Repeat("a", 50)
	h.path = t.TempDir() + "/pair"

	for _, tc := range []struct {
		addr string
		want bool
	}{
		{"127.0.0.1:54321", true},
		{"[::1]:54321", true},
		{"192.0.2.1:54321", false},
		{"[2001:db8::1]:54321", false},
	} {
		if got := allowPrivateSource(tc.addr); got != tc.want {
			t.Fatalf("allowPrivateSource(%q)=%v want %v", tc.addr, got, tc.want)
		}
	}

	pub := h.routes(true)
	req := httptest.NewRequest("POST", "/desktop?action=status", nil)
	req.Header.Set("Authorization", "Bearer "+h.admin)
	w := httptest.NewRecorder()
	pub.ServeHTTP(w, req)
	if w.Code != http.StatusNotFound && w.Code != http.StatusMethodNotAllowed {
		t.Fatalf("public /desktop should be locked, got %d", w.Code)
	}

	priv := h.routes(false)
	req = httptest.NewRequest("POST", "/desktop?action=mac", nil)
	req.RemoteAddr = "127.0.0.1:40000"
	req.Header.Set("Authorization", "Bearer "+h.admin)
	w = httptest.NewRecorder()
	priv.ServeHTTP(w, req)
	if w.Code != 200 {
		t.Fatalf("private /desktop should succeed, got %d", w.Code)
	}
	var issued struct{ Code string }
	if err := json.Unmarshal(w.Body.Bytes(), &issued); err != nil || len(issued.Code) != 12 {
		t.Fatalf("bad mac code: %v %q", err, w.Body.String())
	}

	req = httptest.NewRequest("POST", "/pair?device=mac", strings.NewReader(issued.Code))
	w = httptest.NewRecorder()
	pub.ServeHTTP(w, req)
	if w.Code != http.StatusForbidden {
		t.Fatalf("public mac pair should be forbidden, got %d", w.Code)
	}

	req = httptest.NewRequest("POST", "/pair?device=mac", strings.NewReader(issued.Code))
	req.RemoteAddr = "192.0.2.1:40000"
	w = httptest.NewRecorder()
	priv.ServeHTTP(w, req)
	if w.Code != http.StatusForbidden {
		t.Fatalf("non-loopback source on private mux should be forbidden, got %d", w.Code)
	}

	req = httptest.NewRequest("POST", "/pair?device=mac", strings.NewReader(issued.Code))
	req.RemoteAddr = "127.0.0.1:40000"
	w = httptest.NewRecorder()
	priv.ServeHTTP(w, req)
	if w.Code != 200 || len(w.Body.String()) != 52 {
		t.Fatalf("private mac pair should succeed, got %d %q", w.Code, w.Body.String())
	}

	// Phone pairing stays open on public listener.
	req = httptest.NewRequest("POST", "/desktop?action=issue", nil)
	req.RemoteAddr = "127.0.0.1:40000"
	req.Header.Set("Authorization", "Bearer "+h.admin)
	w = httptest.NewRecorder()
	priv.ServeHTTP(w, req)
	json.Unmarshal(w.Body.Bytes(), &issued)
	req = httptest.NewRequest("POST", "/pair", strings.NewReader(issued.Code))
	w = httptest.NewRecorder()
	pub.ServeHTTP(w, req)
	if w.Code != 200 || len(w.Body.String()) != 52 {
		t.Fatalf("public phone pair should succeed, got %d", w.Code)
	}

	// Private /v1/* proxy must be blocked on public mux and non-loopback sources.
	for _, p := range []string{"/v1/models", "/responses"} {
		req = httptest.NewRequest("GET", p, nil)
		w = httptest.NewRecorder()
		pub.ServeHTTP(w, req)
		if w.Code != http.StatusNotFound {
			t.Fatalf("public %s should be 404, got %d", p, w.Code)
		}
		req = httptest.NewRequest("GET", p, nil)
		req.RemoteAddr = "192.0.2.1:40000"
		w = httptest.NewRecorder()
		priv.ServeHTTP(w, req)
		if w.Code != http.StatusForbidden {
			t.Fatalf("non-loopback private %s should be 403, got %d", p, w.Code)
		}
	}
}

func TestSameInstanceReconnectReplacesOldConn(t *testing.T) {
	key := "test-agent"
	h := newRelay(map[string]string{"default": key})
	srv := httptest.NewServer(h)
	defer srv.Close()
	base := "ws" + strings.TrimPrefix(srv.URL, "http") + "/ws"
	hdr := http.Header{"Authorization": []string{"Bearer " + key}}

	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	c1, _, err := websocket.Dial(ctx, base+"?v=3&inst=instance_alpha_0001", &websocket.DialOptions{HTTPHeader: hdr})
	if err != nil {
		t.Fatal(err)
	}
	defer c1.CloseNow()

	// Different instance must still get 1008.
	cOther, _, err := websocket.Dial(ctx, base+"?v=3&inst=instance_other_0002", &websocket.DialOptions{HTTPHeader: hdr})
	if err != nil {
		t.Fatal(err)
	}
	defer cOther.CloseNow()
	if _, _, err = cOther.Read(ctx); websocket.CloseStatus(err) != websocket.StatusPolicyViolation {
		t.Fatalf("different inst want 1008, got %v", err)
	}

	// Same instance replaces c1 cleanly without deleting the new registry entry.
	c2, _, err := websocket.Dial(ctx, base+"?v=3&inst=instance_alpha_0001", &websocket.DialOptions{HTTPHeader: hdr})
	if err != nil {
		t.Fatal(err)
	}
	defer c2.CloseNow()
	if _, _, err = c1.Read(ctx); err == nil {
		t.Fatal("expected old connection to be closed")
	}
	time.Sleep(50 * time.Millisecond)
	h.mu.Lock()
	active := h.clients["default"]
	h.mu.Unlock()
	if active == nil {
		t.Fatal("replacement connection was removed by old defer")
	}
}
