package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

func TestMobileChat(t *testing.T) {
	var calls atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Header.Get("Authorization") != "Bearer api-test" || r.Header.Get("X-Api-Key") != "" ||
			r.Header.Get("Cookie") != "" || r.Header.Get("X-Forwarded-For") != "" || r.URL.RawQuery != "" {
			t.Error("incorrect forwarding")
		}
		if r.Method == "POST" {
			body, _ := io.ReadAll(r.Body)
			if string(body) != "{}" || r.Header.Get("Accept") != "text/event-stream" {
				t.Error("missing stream request")
			}
		}
		io.WriteString(w, r.URL.Path)
	}))
	defer up.Close()
	t.Setenv("NEXUS_UPSTREAM_URL", up.URL)
	h := newRelay(map[string]string{"": "usb", "default": "desktop"})
	phone := httptest.NewRequest("GET", "/", nil)
	phone.Header.Set("Authorization", "Bearer paired")
	h.slots = []string{authHash(phone)}
	pub := h.routes(true)
	for _, tc := range []struct {
		method, op, token, key, origin string
		code                           int
		path                           string
	}{
		{"GET", "models", "paired", "api-test", "", 200, "/v1/models"},
		{"POST", "responses", "usb", "api-test", "", 200, "/v1/responses"},
		{"POST", "chat", "paired", "api-test", "", 200, "/v1/chat/completions"},
		{"GET", "models", "desktop", "api-test", "", 401, ""},
		{"GET", "models", "unknown", "api-test", "", 401, ""},
		{"GET", "models", "paired", "", "", 401, ""},
		{"GET", "models", "paired", "api-test", "https://example.org", 401, ""},
		{"GET", "models&url=other", "paired", "api-test", "", 404, ""},
		{"POST", "models", "paired", "api-test", "", 404, ""},
		{"GET", "responses", "usb", "api-test", "", 404, ""},
		{"GET", "admin", "usb", "api-test", "", 404, ""},
		{"GET", "models", "revoked", "api-test", "", 401, ""},
	} {
		req := httptest.NewRequest(tc.method, "/ws?mobile="+tc.op, strings.NewReader("{}"))
		req.Header.Set("Authorization", "Bearer "+tc.token)
		req.Header.Set("X-Api-Key", tc.key)
		req.Header.Set("Cookie", "private")
		if tc.origin != "" {
			req.Header.Set("Origin", tc.origin)
		}
		if tc.token == "revoked" {
			h.slots = nil
			req.Header.Set("Authorization", "Bearer paired")
		}
		w := httptest.NewRecorder()
		pub.ServeHTTP(w, req)
		if w.Code != tc.code || w.Body.String() != tc.path || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatalf("%s %s: HTTP %d %q", tc.method, tc.op, w.Code, w.Body.String())
		}
	}
	if calls.Load() != 3 {
		t.Fatal("unauthorized request forwarded")
	}
}
