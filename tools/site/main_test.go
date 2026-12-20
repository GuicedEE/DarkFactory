package main

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http/httptest"
	"testing"
	"time"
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
func TestSessionRestrictions(t *testing.T) {
	loginName = "operator"
	login = []byte("synthetic-test-password")
	req := httptest.NewRequest("POST", "/api/monitor/login", bytes.NewBufferString(`{"username":"operator","password":"synthetic-test-password"}`))
	req.Header.Set("Origin", site)
	req.Header.Set("Sec-Fetch-Site", "same-origin")
	w := httptest.NewRecorder()
	monitor(w, req)
	if w.Code != 200 || len(w.Result().Cookies()) != 1 {
		t.Fatal("login failed")
	}
	cookie := w.Result().Cookies()[0]
	history := httptest.NewRequest("GET", "/api/monitor/history", nil)
	history.Header.Set("Sec-Fetch-Site", "same-origin")
	history.AddCookie(cookie)
	result := httptest.NewRecorder()
	monitor(result, history)
	if result.Header().Get("X-Monitor-User") != loginName || result.Header().Get("X-Board-Admin") != "enabled" {
		t.Fatal("configured login did not receive board access")
	}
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

func TestBoardControlAcknowledgement(t *testing.T) {
	access = bytes.Repeat([]byte("k"), 48)
	login = []byte("fixture-only")
	report := func(ack string) *httptest.ResponseRecorder {
		data := map[string]any{"capacity": 3, "boards": []map[string]any{{"organization": "Example", "project": 1, "mode": "MONITOR", "revision": 3, "polling": ack != "", "enabled": ack != ""}}, "ack": ack, "accepted": true}
		body, _ := json.Marshal(data)
		req := httptest.NewRequest("POST", "/api/boards/sync", bytes.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+string(access))
		w := httptest.NewRecorder()
		syncBoards(w, req)
		return w
	}
	if report("").Code != 204 {
		t.Fatal("initial report")
	}
	send := func(cookie string, body string) *httptest.ResponseRecorder {
		req := httptest.NewRequest("POST", "/api/monitor/admin/boards", bytes.NewBufferString(body))
		req.Header.Set("Origin", site)
		req.Header.Set("Sec-Fetch-Site", "same-origin")
		req.Header.Set("X-Factory-Admin", "1")
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Cookie", "factory.monitor="+cookie)
		w := httptest.NewRecorder()
		monitor(w, req)
		return w
	}
	const start = `{"organization":"Example","project":1,"mode":"MONITOR","revision":3,"polling":false,"action":"start"}`
	if send("fake", start).Code != 403 {
		t.Fatal("unauthenticated")
	}
	sessions["owner"] = time.Now().Add(time.Minute)
	if send("owner", `{"action":"configure","command":"invalid"}`).Code != 400 {
		t.Fatal("accepted unknown field")
	}
	if send("owner", `{"action":"start","organization":"Other","project":1}`).Code != 409 {
		t.Fatal("accepted unknown board")
	}
	done := make(chan int, 1)
	go func() { done <- send("owner", start).Code }()
	var edit struct{ ID, Action string }
	for i := 0; i < 100; i++ {
		if next := report(""); next.Code == 200 {
			json.Unmarshal(next.Body.Bytes(), &edit)
			break
		}
		time.Sleep(time.Millisecond * 10)
	}
	if edit.ID == "" || edit.Action != "start" {
		t.Fatal("missing start")
	}
	if report("").Code != 204 {
		t.Fatal("duplicate start")
	}
	report(edit.ID)
	if <-done != 200 {
		t.Fatal("missing confirmation")
	}
	if send("owner", start).Code != 409 {
		t.Fatal("stale start accepted")
	}
}
