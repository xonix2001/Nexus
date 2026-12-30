package main

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

// A private agent can omit previously uploaded image URLs. The credential
// below lives only for its authenticated websocket, never in a phone roster.
// Cache entries are additionally scoped to the original API authorization.
const uploadLimit = 16 << 20
const imageBudget = 24 << 20
const uploadHeader = "Nexus-Upload"
const cacheResult = "Nexus-Image-Result"

var errImageMiss = errors.New("image missing")
var errEnvelope = errors.New("invalid upload")

// The receiver counts bytes actually read over the network, rather than
// bytes buffered at the sending host. Only annotate a matching host reply.
type uploadMeter struct {
	io.Reader
	total    int64
	received atomic.Int64
}

func (m *uploadMeter) Read(b []byte) (int, error) {
	n, err := m.Reader.Read(b)
	m.received.Add(int64(n))
	return n, err
}

func (c *imageCache) progress(msg map[string]json.RawMessage) {
	if string(msg["type"]) != `"runStatus"` || string(msg["busy"]) != "true" || string(msg["backend"]) != `"codex"` {
		return
	}
	var tid string
	if json.Unmarshal(msg["threadId"], &tid) != nil || tid == "" {
		return
	}
	if value, ok := c.active.Load(tid); ok {
		m := value.(*uploadMeter)
		percent := min(99, 100*m.received.Load()/m.total)
		msg["uploadPercent"] = json.RawMessage(strconv.FormatInt(percent, 10))
	}
}

type imageCache struct {
	active sync.Map
	mu     sync.Mutex
	token  string
	images map[[32]byte][]byte
	size   int
	expiry *time.Timer
	until  time.Time
	closed bool
}

func (c *imageCache) clear() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.closed = true
	if c.expiry != nil {
		c.expiry.Stop()
	}
	c.images = nil
	c.size = 0
}

func (c *imageCache) expire() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !time.Now().Before(c.until) {
		c.images = nil
		c.size = 0
	}
}

func imageKey(scope string, digest []byte) [32]byte {
	return sha256.Sum256(append([]byte(scope), digest...))
}

// gzip(SHA256(original) || (tag:u8, length:u32be, bytes)*).
// References are never forwarded. A miss is signalled before the upstream
// is contacted, the only case where the sender can safely fill in the images.
func (c *imageCache) unpack(body io.Reader, scope string) ([]byte, error) {
	z, err := gzip.NewReader(io.LimitReader(body, uploadLimit+65536))
	if err != nil {
		return nil, errEnvelope
	}
	defer z.Close()
	raw, err := io.ReadAll(io.LimitReader(z, uploadLimit+4097))
	if err != nil || len(raw) < 37 || len(raw) > uploadLimit+4096 {
		return nil, errEnvelope
	}
	sum, raw := raw[:32], raw[32:]
	var out bytes.Buffer
	pending := map[[32]byte][]byte{}
	used := false
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil, errEnvelope
	}
	if !time.Now().Before(c.until) {
		c.images = nil
		c.size = 0
	}
	for i := 0; len(raw) > 0; i++ {
		if i >= 257 || len(raw) < 5 {
			return nil, errEnvelope
		}
		tag, n := raw[0], int(binary.BigEndian.Uint32(raw[1:5]))
		raw = raw[5:]
		if n <= 0 || n > len(raw) {
			return nil, errEnvelope
		}
		part := raw[:n]
		raw = raw[n:]
		switch tag {
		case 0:
		case 1:
			if n < 8192 || !bytes.HasPrefix(part, []byte("data:image/")) || !bytes.Contains(part[:80], []byte(";base64,")) {
				return nil, errEnvelope
			}
			digest := sha256.Sum256(part)
			pending[imageKey(scope, digest[:])] = part
		case 2:
			if n != 32 {
				return nil, errEnvelope
			}
			used = true
			part = c.images[imageKey(scope, part)]
			if part == nil {
				return nil, errImageMiss
			}
		default:
			return nil, errEnvelope
		}
		if out.Len()+len(part) > uploadLimit {
			return nil, errEnvelope
		}
		out.Write(part)
	}
	got := sha256.Sum256(out.Bytes())
	if out.Len() == 0 || !bytes.Equal(sum, got[:]) {
		return nil, errEnvelope
	}
	if c.images == nil {
		c.images = make(map[[32]byte][]byte)
	}
	for key, part := range pending {
		if c.images[key] != nil {
			continue
		}
		for c.size+len(part) > imageBudget {
			for k, v := range c.images {
				c.size -= len(v)
				delete(c.images, k)
				break
			}
		}
		c.images[key] = bytes.Clone(part)
		c.size += len(part)
	}
	if c.size > 0 && (used || len(pending) > 0) {
		const ttl = 15 * time.Minute
		c.until = time.Now().Add(ttl)
		if c.expiry == nil {
			c.expiry = time.AfterFunc(ttl, c.expire)
		} else {
			c.expiry.Reset(ttl)
		}
	}
	return out.Bytes(), nil
}

func (h *relay) upload(proxy http.Handler) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		key := r.Header.Get(uploadHeader)
		if key == "" || r.Header.Get("Origin") != "" || r.Header.Get("Authorization") == "" || r.Header.Get("Content-Encoding") != "" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		var cache *imageCache
		h.mu.Lock()
		for _, p := range h.clients {
			if p.upload != nil && subtle.ConstantTimeCompare([]byte(p.upload.token), []byte(key)) == 1 {
				cache = p.upload
				break
			}
		}
		h.mu.Unlock()
		if cache == nil {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		meter := &uploadMeter{Reader: r.Body, total: r.ContentLength}
		tid := r.Header.Get("Thread-Id")
		if tid != "" && len(tid) <= 128 && meter.total > 0 {
			cache.active.Store(tid, meter)
		}
		data, err := cache.unpack(meter, authHash(r))
		if tid != "" {
			cache.active.CompareAndDelete(tid, meter)
		}
		if err == errImageMiss {
			w.Header().Set(cacheResult, "miss")
			w.WriteHeader(http.StatusConflict)
			return
		}
		if err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		r.Header.Del(uploadHeader)
		r.Header.Del(cacheResult)
		r.Header.Set("Content-Length", strconv.Itoa(len(data)))
		r.Body = io.NopCloser(bytes.NewReader(data))
		r.ContentLength = int64(len(data))
		r.TransferEncoding = nil
		r.URL.Path = r.URL.Path[len("/nexus"):]
		r.URL.RawPath = ""
		proxy.ServeHTTP(w, r)
	}
}
