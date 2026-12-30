package main

import (
	"context"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Paired phone HTTPS fallback for the same three operations as the UDP tunnel.
// Reconstruct the upstream request so no relay credentials, control headers,
// client-selected URLs or query parameters reach the model service.
func (h *relay) mobileChat(w http.ResponseWriter, r *http.Request, proxy http.Handler) {
	w.Header().Set("Cache-Control", "no-store")
	if !h.authorizedPhone(r) {
		w.Header().Set("Nexus-Pairing", "required")
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	var path string
	switch r.Method + " " + r.URL.RawQuery {
	case "GET mobile=models":
		path = "/v1/models"
	case "POST mobile=responses":
		path = "/v1/responses"
	case "POST mobile=chat":
		path = "/v1/chat/completions"
	default:
		w.WriteHeader(http.StatusNotFound)
		return
	}
	key := r.Header.Get("X-Api-Key")
	if len(r.Header.Values("X-Api-Key")) != 1 || key == "" || strings.ContainsAny(key, " ,\t") {
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	const limit = 32 << 20
	if r.ContentLength > limit {
		w.WriteHeader(http.StatusRequestEntityTooLarge)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 155*time.Second)
	defer cancel()
	req := &http.Request{
		Method: r.Method, URL: &url.URL{Path: path},
		Header: http.Header{"Authorization": {"Bearer " + key}},
	}
	if r.Method == http.MethodPost {
		req.Body = http.MaxBytesReader(w, r.Body, limit)
		req.ContentLength = r.ContentLength
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "text/event-stream")
	}
	proxy.ServeHTTP(w, req.WithContext(ctx))
}
