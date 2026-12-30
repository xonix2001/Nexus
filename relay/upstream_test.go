package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestOriginPolicy(t *testing.T) {
	for _, raw := range []string{"", "http://example.org", "https://" + "guest" + "@relay.invalid", "https://example.org/?x=1", "https://example.org/v1"} {
		t.Setenv("NEXUS_UPSTREAM_URL", raw)
		if upstreamURL() != nil {
			t.Fatal("accepted invalid upstream origin")
		}
	}
	t.Setenv("NEXUS_UPSTREAM_URL", "")
	w := httptest.NewRecorder()
	modelProxy().ServeHTTP(w, httptest.NewRequest("GET", "/v1/models", nil))
	if w.Code != 503 {
		t.Fatal("missing upstream must be disabled")
	}
}

func TestModelHeadersAndRedirect(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.RawQuery != "" || r.Header.Get("Cookie") != "" || r.Header.Get("X-Api-Key") != "" || r.Header.Get("Authorization") != "Bearer fixture" {
			t.Error("unexpected metadata")
		}
		w.Header().Set("Set-Cookie", "mock=1")
		w.Header().Set("Server", "fixture")
		if r.URL.Path == "/v1/models" {
			w.WriteHeader(200)
			return
		}
		http.Redirect(w, r, "https://example.invalid", 302)
	}))
	defer backend.Close()
	t.Setenv("NEXUS_UPSTREAM_URL", backend.URL)
	proxy := modelProxy()
	for _, tc := range []struct {
		method, path string
		code         int
	}{{"GET", "/models?test=1", 200}, {"POST", "/v1/responses", 502}, {"GET", "/responses", 405}} {
		r := httptest.NewRequest(tc.method, tc.path, nil)
		r.Header.Set("Authorization", "Bearer fixture")
		r.Header.Set("Cookie", "mock=1")
		r.Header.Set("X-Api-Key", "discard")
		w := httptest.NewRecorder()
		proxy.ServeHTTP(w, r)
		if w.Code != tc.code || w.Header().Get("Set-Cookie") != "" || w.Header().Get("Location") != "" || w.Header().Get("Server") != "" {
			t.Fatal("unexpected response metadata or status")
		}
	}
}
