package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestPair(t *testing.T) {
	h := newRelay(map[string]string{"default": "pc"})
	h.admin = strings.Repeat("a", 50)
	h.path = t.TempDir() + "/phone"
	call := func(fn http.HandlerFunc, url, auth, data string, status int) string {
		r := httptest.NewRequest("POST", url, strings.NewReader(data))
		r.Header.Set("Authorization", "Bearer "+auth)
		w := httptest.NewRecorder()
		fn(w, r)
		if w.Code != status {
			t.Fatal(w.Code, status)
		}
		return w.Body.String()
	}
	issue := func() string {
		var v struct{ Code string }
		json.Unmarshal([]byte(call(h.desktop, "/desktop?action=issue", h.admin, "", 200)), &v)
		return v.Code
	}
	call(h.desktop, "/desktop?action=issue", "pc", "", 401)
	code := issue()
	h.expires = time.Now().Add(-time.Second)
	call(h.redeem, "/pair", "", code, 403)
	code = issue()
	for range 5 {
		call(h.redeem, "/pair", "", "xxxxxxxxxxxx", 403)
	}
	call(h.redeem, "/pair", "", code, 403)
	code = issue()
	token := call(h.redeem, "/pair", "", code, 200)
	call(h.redeem, "/pair", "", code, 403)
	r := httptest.NewRequest("GET", "/ws", nil)
	r.Header.Set("Authorization", "Bearer "+token)
	if !h.matchesPhone(r) {
		t.Fatal("authentication")
	}
	call(h.desktop, "/desktop?action=revoke", h.admin, "", 200)
	if h.matchesPhone(r) {
		t.Fatal("revoke")
	}
}
