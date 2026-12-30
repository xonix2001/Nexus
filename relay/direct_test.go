package main

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestDirectReplayAndHKDF(t *testing.T) {
	var r dtReplay
	if r.checkAndMark(0) {
		t.Fatal("seq 0 must be rejected")
	}
	if !r.checkAndMark(10) || r.checkAndMark(10) {
		t.Fatal("replay of seq 10 must be rejected")
	}
	if !r.checkAndMark(1) || r.checkAndMark(1) {
		t.Fatal("out-of-order within window should pass once")
	}
	if !r.checkAndMark(600) {
		t.Fatal("forward jump should pass")
	}
	if r.checkAndMark(50) {
		t.Fatal("seq behind 512 window must be rejected")
	}
	if !r.checkAndMark(200) {
		t.Fatal("seq 200 within 512 of 600 should pass")
	}
	if r.checkAndMark(200) {
		t.Fatal("duplicate 200 should be rejected")
	}
}

func TestDirectHandshakeFileAndHTTP(t *testing.T) {
	// Mock Sub2API backend streaming multi-byte UTF-8 Chinese SSE across boundary.
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/responses" {
			http.NotFound(w, r)
			return
		}
		if r.Header.Get("Authorization") != "Bearer mock-model" {
			w.WriteHeader(401)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		flusher := w.(http.Flusher)
		chunk := "data: {\"text\":\"" + strings.Repeat("你好世界🚀", 1200) + "\"}\n\n"
		// Deliberately split mid-UTF8 rune.
		b := []byte(chunk)
		w.Write(b[:4097])
		flusher.Flush()
		time.Sleep(15 * time.Millisecond)
		w.Write(b[4097:])
		flusher.Flush()
	}))
	defer api.Close()
	t.Setenv("NEXUS_UPSTREAM_URL", api.URL)

	r := newRelay(map[string]string{"": "test-phone", "default": "test-agent"})
	hub, err := startDirectHub(r, 0)
	if err != nil {
		t.Fatal(err)
	}
	hub.allowLoopback = true
	defer hub.close()
	r.direct = hub

	// Capture answer sent to peer via WebSocket mock (use httptest websocket pair).
	cPriv, _ := ecdh.P256().GenerateKey(rand.Reader)
	cSock, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer cSock.Close()
	_ = cSock.SetDeadline(time.Now().Add(6 * time.Second))

	// Directly invoke acceptOffer using a real session wired via peer.swapDirect.
	offerBytes, _ := json.Marshal(map[string]any{
		"type":  "directOffer",
		"pub":   base64.StdEncoding.EncodeToString(cPriv.PublicKey().Bytes()),
		"addrs": []string{cSock.LocalAddr().String()},
	})
	var p peer
	p.multi = true
	// Run acceptOffer directly without WS by deriving keys from hub.sessions after offer.
	var offer directOffer
	json.Unmarshal(offerBytes, &offer)
	sPriv, _ := ecdh.P256().GenerateKey(rand.Reader)
	cPub, _ := ecdh.P256().NewPublicKey(cPriv.PublicKey().Bytes())
	shared, _ := sPriv.ECDH(cPub)
	var sid [16]byte
	rand.Read(sid[:])
	c2sBlock, _ := aes.NewCipher(dtHKDF(sid[:], shared, "nexus-direct-c2s-v1"))
	s2cBlock, _ := aes.NewCipher(dtHKDF(sid[:], shared, "nexus-direct-s2c-v1"))
	c2sGCM, _ := cipher.NewGCM(c2sBlock)
	s2cGCM, _ := cipher.NewGCM(s2cBlock)
	ds := newDTSession(hub, &p, "usb", sid, c2sGCM, s2cGCM, []*net.UDPAddr{cSock.LocalAddr().(*net.UDPAddr)})
	p.swapDirect(ds)
	hub.mu.Lock()
	hub.sessions[sid] = ds
	hub.mu.Unlock()
	go ds.run()
	defer ds.close()

	hubAddr := &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: hub.port}
	var cSeq uint64
	sendPkt := func(plain []byte) {
		cSeq++
		var h [dtHeaderLen]byte
		h[0] = dtVersion
		h[1] = dtDirC2S
		copy(h[2:18], sid[:])
		binary.BigEndian.PutUint64(h[18:26], cSeq)
		var nonce [12]byte
		nonce[0] = dtDirC2S
		binary.BigEndian.PutUint64(nonce[4:12], cSeq)
		pkt := c2sGCM.Seal(append([]byte(nil), h[:]...), nonce[:], plain, h[:])
		if _, err := cSock.WriteToUDP(pkt, hubAddr); err != nil {
			t.Fatal(err)
		}
	}
	sendMsg := func(lane byte, msgID uint32, body []byte) {
		frags := (len(body) + dtMaxFrag - 1) / dtMaxFrag
		for i := 0; i < frags; i++ {
			lo, hi := i*dtMaxFrag, min((i+1)*dtMaxFrag, len(body))
			pkt := make([]byte, 10+(hi-lo))
			pkt[0] = dtTypeMsgFrag
			pkt[1] = lane
			binary.BigEndian.PutUint32(pkt[2:6], msgID)
			binary.BigEndian.PutUint16(pkt[6:8], uint16(i))
			binary.BigEndian.PutUint16(pkt[8:10], uint16(frags))
			copy(pkt[10:], body[lo:hi])
			sendPkt(pkt)
		}
	}
	recvPkt := func() []byte {
		buf := make([]byte, 2048)
		n, _, err := cSock.ReadFromUDP(buf)
		if err != nil {
			t.Fatal(err)
		}
		raw := buf[:n]
		if raw[0] != dtVersion || raw[1] != dtDirS2C {
			return nil
		}
		var nonce [12]byte
		nonce[0] = dtDirS2C
		copy(nonce[4:12], raw[18:26])
		plain, err := s2cGCM.Open(nil, nonce[:], raw[dtHeaderLen:], raw[:dtHeaderLen])
		if err != nil {
			t.Fatal(err)
		}
		return plain
	}

	// 1. Handshake
	var punch [9]byte
	punch[0] = dtTypePunch
	binary.BigEndian.PutUint64(punch[1:9], uint64(time.Now().UnixNano()))
	sendPkt(punch[:])
	deadline := time.Now().Add(2 * time.Second)
	for !ds.isReady() && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if !ds.isReady() {
		t.Fatal("direct session did not become ready")
	}

	// 2. Test tampered packet does not break session or get accepted.
	var bad [dtHeaderLen + dtTagLen + 5]byte
	bad[0] = dtVersion
	bad[1] = dtDirC2S
	copy(bad[2:18], sid[:])
	binary.BigEndian.PutUint64(bad[18:26], 999999)
	cSock.WriteToUDP(bad[:], hubAddr)

	// 3. Test Direct HTTP/SSE with split multi-byte Chinese UTF-8.
	sendMsg(dtLaneHTTP, 1, mustJSON(map[string]any{
		"id":      1,
		"op":      "req",
		"method":  "POST",
		"path":    "/v1/responses",
		"headers": map[string]string{"Authorization": "Bearer mock-model", "Content-Type": "application/json"},
		"body":    "{}",
	}))
	// Test disallowed path is blocked.
	sendMsg(dtLaneHTTP, 2, mustJSON(map[string]any{"id": 2, "op": "req", "method": "GET", "path": "/desktop?action=issue"}))

	// 4. Test 300 KB raw binary file download.
	fileBytes := make([]byte, 300*1024)
	rand.Read(fileBytes)
	wantHash := sha256.Sum256(fileBytes)
	go func() {
		for off := 0; off < len(fileBytes); off += 64 * 1024 {
			hi := min(off+64*1024, len(fileBytes))
			env := mustJSON(map[string]any{
				"payload": map[string]any{
					"type":    "fileChunk",
					"request": "req1",
					"name":    "test.bin",
					"size":    len(fileBytes),
					"offset":  off,
					"data":    base64.StdEncoding.EncodeToString(fileBytes[off:hi]),
				},
			})
			if !ds.feedFileChunk(env) {
				t.Errorf("feedFileChunk failed at %d", off)
				return
			}
		}
	}()

	var mu sync.Mutex
	partials := map[uint64][][]byte{}
	var sseBuf strings.Builder
	gotStatus := 0
	gotEnd := false
	gotDisallowed := false
	fileChunks := map[uint32][]byte{}
	fileTotal := uint32(0)
	fileID := uint32(0)
	cum := uint32(0)
	dropCounter := 0

	sendFileAck := func() {
		var ack [41]byte
		ack[0] = dtTypeFileAck
		binary.BigEndian.PutUint32(ack[1:5], fileID)
		binary.BigEndian.PutUint32(ack[5:9], cum)
		for w := 0; w < 4; w++ {
			var word uint64
			for b := 0; b < 64; b++ {
				if _, ok := fileChunks[cum+1+uint32(w*64+b)]; ok {
					word |= uint64(1) << uint(b)
				}
			}
			binary.BigEndian.PutUint64(ack[9+8*w:17+8*w], word)
		}
		sendPkt(ack[:])
	}

	until := time.Now().Add(5 * time.Second)
	for time.Now().Before(until) && !(gotEnd && gotDisallowed && fileTotal > 0 && cum == fileTotal) {
		plain := recvPkt()
		if len(plain) == 0 {
			continue
		}
		switch plain[0] {
		case dtTypeMsgFrag:
			lane := plain[1]
			mid := binary.BigEndian.Uint32(plain[2:6])
			fi := int(binary.BigEndian.Uint16(plain[6:8]))
			fc := int(binary.BigEndian.Uint16(plain[8:10]))
			k := dtKey(lane, mid)
			mu.Lock()
			arr := partials[k]
			if arr == nil {
				arr = make([][]byte, fc)
				partials[k] = arr
			}
			if arr[fi] == nil {
				arr[fi] = append([]byte(nil), plain[10:]...)
			}
			done := true
			for _, x := range arr {
				if x == nil {
					done = false
					break
				}
			}
			if done {
				var full bytes.Buffer
				for _, x := range arr {
					full.Write(x)
				}
				delete(partials, k)
				var ack [9]byte
				ack[0] = dtTypeMsgAck
				ack[1] = lane
				binary.BigEndian.PutUint32(ack[2:6], mid)
				binary.BigEndian.PutUint16(ack[6:8], uint16(fc))
				sendPkt(ack[:])
				var m map[string]any
				json.Unmarshal(full.Bytes(), &m)
				if lane == dtLaneHTTP {
					switch m["op"] {
					case "res":
						gotStatus = int(m["status"].(float64))
					case "data":
						if int(m["id"].(float64)) == 1 {
							sseBuf.WriteString(m["chunk"].(string))
						}
					case "end":
						if int(m["id"].(float64)) == 1 {
							gotEnd = true
						}
					case "err":
						if int(m["id"].(float64)) == 2 {
							gotDisallowed = true
						}
					}
				} else if lane == dtLaneFile && m["op"] == "start" {
					fileID = uint32(m["fileId"].(float64))
					fileTotal = uint32(m["chunks"].(float64))
				}
			}
			mu.Unlock()
		case dtTypeFileData:
			dropCounter++
			// Drop every 10th packet to verify SACK retransmission!
			if dropCounter%10 == 0 && dropCounter < 50 {
				continue
			}
			fid := binary.BigEndian.Uint32(plain[1:5])
			idx := binary.BigEndian.Uint32(plain[5:9])
			tot := binary.BigEndian.Uint32(plain[9:13])
			fileID, fileTotal = fid, tot
			if _, ok := fileChunks[idx]; !ok {
				fileChunks[idx] = append([]byte(nil), plain[13:]...)
			}
			prevCum := cum
			for {
				if _, ok := fileChunks[cum]; ok {
					cum++
				} else {
					break
				}
			}
			if cum != prevCum || idx%16 == 0 || cum == tot {
				sendFileAck()
			}
		}
	}
	if gotStatus != 200 || !gotEnd || !gotDisallowed {
		t.Fatalf("HTTP test failed: status=%d end=%v disallowed=%v", gotStatus, gotEnd, gotDisallowed)
	}
	wantSSE := "data: {\"text\":\"" + strings.Repeat("你好世界🚀", 1200) + "\"}\n\n"
	if sseBuf.String() != wantSSE {
		t.Fatalf("SSE mismatch: got len=%d want len=%d (contains replacement=%v)", sseBuf.Len(), len(wantSSE), strings.ContainsRune(sseBuf.String(), '\uFFFD'))
	}
	if fileTotal == 0 || cum != fileTotal {
		t.Fatalf("file transfer incomplete: %d/%d", cum, fileTotal)
	}
	var assembled bytes.Buffer
	for i := uint32(0); i < fileTotal; i++ {
		assembled.Write(fileChunks[i])
	}
	if sha256.Sum256(assembled.Bytes()) != wantHash {
		t.Fatal("file SHA-256 mismatch!")
	}
}
