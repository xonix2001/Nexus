package main

import (
	"errors"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"os"
	"strings"
	"time"
)

// Accept only an explicit origin. Never discover an upstream from host files.
func upstreamURL() *url.URL {
	u, err := url.Parse(strings.TrimRight(os.Getenv("NEXUS_UPSTREAM_URL"), "/"))
	if err != nil || u.Hostname() == "" || u.User != nil || u.Path != "" || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" {
		return nil
	}
	ip, _ := netip.ParseAddr(u.Hostname())
	if u.Scheme != "https" && !(u.Scheme == "http" && ip.IsLoopback()) {
		return nil
	}
	return u
}

func modelOperation(method, path string) bool {
	return dtAllowedPaths[path] && ((method == "GET" && path == "/v1/models") || (method == "POST" && path != "/v1/models"))
}

func modelProxy() http.Handler {
	u := upstreamURL()
	if u == nil {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusServiceUnavailable) })
	}
	rp := &httputil.ReverseProxy{
		FlushInterval: -1,
		ErrorLog:      log.New(io.Discard, "", 0),
		ModifyResponse: func(resp *http.Response) error {
			if resp.StatusCode >= 300 && resp.StatusCode < 400 {
				return errors.New("upstream redirect rejected")
			}
			keep := http.Header{"Cache-Control": {"no-store"}}
			for _, name := range []string{"Content-Type", "Content-Encoding", "Retry-After", "Content-Length"} {
				if v := resp.Header.Get(name); v != "" {
					keep.Set(name, v)
				}
			}
			resp.Header = keep
			resp.Trailer = nil
			return nil
		},
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(u)
			pr.Out.Host = u.Host
			pr.Out.Header = http.Header{"Accept-Encoding": {"identity"}}
			for _, k := range []string{"Authorization", "Content-Type", "Accept"} {
				if v := pr.In.Header.Get(k); v != "" {
					pr.Out.Header.Set(k, v)
				}
			}
		},
		Transport: &http.Transport{MaxIdleConnsPerHost: 32, IdleConnTimeout: 60 * time.Second, ResponseHeaderTimeout: 155 * time.Second},
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if len(r.Header.Values("Origin")) != 0 || len(r.Header.Values("Authorization")) != 1 || !strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		path := r.URL.Path
		if !strings.HasPrefix(path, "/v1/") {
			path = "/v1" + path
		}
		if !modelOperation(r.Method, path) {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		r.URL.Path = path
		r.URL.RawPath = ""
		r.URL.RawQuery = ""
		rp.ServeHTTP(w, r)
	})
}
