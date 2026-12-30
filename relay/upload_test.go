package main

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"io"
	"testing"
	"time"
)

func TestUploadMeter(t *testing.T) {
	c := &imageCache{}
	m := &uploadMeter{Reader: bytes.NewReader(make([]byte, 530)), total: 1000}
	c.active.Store("alpha", m)
	if _, err := io.Copy(io.Discard, m); err != nil {
		t.Fatal(err)
	}
	for _, v := range []struct{ tid, kind, backend, busy, want string }{
		{"alpha", "runStatus", "codex", "true", "53"},
		{"beta", "runStatus", "codex", "true", ""},
		{"alpha", "runStatus", "codex", "false", ""},
		{"alpha", "runStatus", "antigravity", "true", ""},
		{"alpha", "delta", "codex", "true", ""},
	} {
		msg := map[string]json.RawMessage{"type": mustJSON(v.kind), "backend": mustJSON(v.backend), "busy": []byte(v.busy), "threadId": mustJSON(v.tid)}
		c.progress(msg)
		if string(msg["uploadPercent"]) != v.want {
			t.Fatalf("unexpected status %v", v)
		}
	}
}

func TestImageExpiryAndIntegrity(t *testing.T) {
	image := append([]byte("data:image/jpeg;base64,"), bytes.Repeat([]byte("A"), 16384)...)
	packet := func(ref, invalid bool) io.Reader {
		var b bytes.Buffer
		w := gzip.NewWriter(&b)
		digest := sha256.Sum256(image)
		if invalid {
			digest[0] ^= 1
		}
		w.Write(digest[:])
		part := image
		if ref {
			w.Write([]byte{2})
			part = digest[:]
		} else {
			w.Write([]byte{1})
		}
		binary.Write(w, binary.BigEndian, uint32(len(part)))
		w.Write(part)
		w.Close()
		return &b
	}
	c := &imageCache{}
	defer c.clear()
	if _, err := c.unpack(packet(false, true), "auth"); err != errEnvelope || c.size != 0 {
		t.Fatal("bad digest cached")
	}
	for _, ref := range []bool{false, true} {
		if body, err := c.unpack(packet(ref, false), "auth"); err != nil || !bytes.Equal(body, image) {
			t.Fatal("changed body", err)
		}
	}
	if _, err := c.unpack(packet(true, false), "other"); err != errImageMiss {
		t.Fatal("cross-key cache hit")
	}
	c.mu.Lock()
	c.until = time.Now().Add(-time.Second)
	c.mu.Unlock()
	c.expire()
	if _, err := c.unpack(packet(true, false), "auth"); err != errImageMiss {
		t.Fatal("expired cache hit")
	}
	c.clear()
	if _, err := c.unpack(packet(false, false), "auth"); err == nil {
		t.Fatal("closed session accepted upload")
	}
}
