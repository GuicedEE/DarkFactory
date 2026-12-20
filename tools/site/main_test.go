package main

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http/httptest"
	"testing"
)

func TestSignedInbox(t *testing.T) {
	signing = []byte("fixture-signing-key")
	access = []byte("fixture-inbox-key")
	body := []byte(`{"organization":{"login":"Example"}}`)
	mac := hmac.New(sha256.New, signing)
	mac.Write(body)
	sig := "sha256=" + hex.EncodeToString(mac.Sum(nil))
	for _, test := range []struct {
		payload []byte
		status  int
	}{{[]byte("{}"), 401}, {body, 202}} {
		req := httptest.NewRequest("POST", "/api/github/webhook", bytes.NewReader(test.payload))
		req.Header.Set("X-GitHub-Delivery", "fixture")
		req.Header.Set("X-GitHub-Event", "projects_v2_item")
		req.Header.Set("X-Hub-Signature-256", sig)
		w := httptest.NewRecorder()
		delivery(w, req)
		if w.Code != test.status {
			t.Fatalf("delivery %d", w.Code)
		}
	}
	for _, test := range []struct {
		auth   string
		status int
	}{{"", 403}, {"Bearer fixture-inbox-key", 200}} {
		req := httptest.NewRequest("POST", "/api/github/inbox", bytes.NewBufferString(`{"state":"Idle"}`))
		req.Header.Set("Authorization", test.auth)
		w := httptest.NewRecorder()
		consume(w, req)
		if w.Code != test.status {
			t.Fatalf("inbox %d", w.Code)
		}
		if w.Code == 200 {
			var msg message
			if json.Unmarshal(w.Body.Bytes(), &msg) != nil || msg.Signature != sig || !bytes.Equal(msg.Body, body) {
				t.Fatal("signed payload changed")
			}
		}
	}
}
func TestReadOnly(t *testing.T) {
	login = []byte("synthetic-test-password")
	req := httptest.NewRequest("POST", "/api/monitor/login", bytes.NewBufferString(`{"username":"gedmarc","password":"synthetic-test-password"}`))
	req.Header.Set("Origin", site)
	req.Header.Set("Sec-Fetch-Site", "same-origin")
	w := httptest.NewRecorder()
	monitor(w, req)
	if w.Code != 200 || len(w.Result().Cookies()) != 1 {
		t.Fatal("login failed")
	}
	cookie := w.Result().Cookies()[0]
	if !cookie.Secure || !cookie.HttpOnly {
		t.Fatal("cookie flags")
	}
	req = httptest.NewRequest("POST", "/api/monitor/admin/board-control", nil)
	req.Header.Set("Origin", site)
	req.Header.Set("Sec-Fetch-Site", "same-origin")
	req.AddCookie(cookie)
	w = httptest.NewRecorder()
	monitor(w, req)
	if w.Code != 403 {
		t.Fatal("remote execution allowed")
	}
}
