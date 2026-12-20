// Native HTTPS site backend behind nginx. The Java factory owns execution policy.
package main

import (
	"bytes"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

const site = "https://factory.guiced.net"

type message struct {
	Event, Delivery, Signature string
	Body                       []byte
}

var inbox = make(chan message, 32)
var access, signing, login []byte
var loginName string
var sessions = map[string]time.Time{}
var mu sync.Mutex
var activity = []byte(`{"admin":false,"state":"Waiting","scans":0,"issues":0,"agents":0,"hours":[],"recent":[]}`)
var updated time.Time

func secret(name string) []byte {
	data, err := os.ReadFile(filepath.Join(os.Getenv("CREDENTIALS_DIRECTORY"), name))
	if err != nil || len(bytes.TrimSpace(data)) < 32 {
		log.Fatal("missing credential ", name)
	}
	return bytes.TrimSpace(data)
}
func delivery(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" {
		w.WriteHeader(405)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 2<<20))
	if err != nil {
		w.WriteHeader(413)
		return
	}
	m := message{r.Header.Get("X-GitHub-Event"), r.Header.Get("X-GitHub-Delivery"), r.Header.Get("X-Hub-Signature-256"), body}
	mac := hmac.New(sha256.New, signing)
	mac.Write(body)
	if !hmac.Equal([]byte(m.Signature), []byte("sha256="+hex.EncodeToString(mac.Sum(nil)))) {
		w.WriteHeader(401)
		return
	}
	if !json.Valid(body) || m.Delivery == "" {
		w.WriteHeader(400)
		return
	}
	switch m.Event {
	case "projects_v2_item", "issues", "issue_dependencies", "ping":
		select {
		case inbox <- m:
			w.WriteHeader(202)
		default:
			w.WriteHeader(503)
		}
	default:
		w.WriteHeader(204)
	}
}
func consume(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+string(access))) != 1 {
		w.WriteHeader(403)
		return
	}
	// Only aggregate counters leave the factory through this endpoint.
	var counts struct {
		Scans, Issues, Agents int
		State                 string
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 1024)).Decode(&counts) != nil {
		w.WriteHeader(400)
		return
	}
	if counts.State != "Running" && counts.State != "Idle" && counts.State != "Stopping" {
		w.WriteHeader(400)
		return
	}
	mu.Lock()
	activity, _ = json.Marshal(map[string]any{"admin": false, "state": counts.State, "scans": counts.Scans, "issues": counts.Issues, "agents": counts.Agents, "hours": []int{}, "recent": []int{}})
	updated = time.Now()
	mu.Unlock()
	select {
	case m := <-inbox:
		json.NewEncoder(w).Encode(m)
	case <-time.After(15 * time.Second):
		w.WriteHeader(204)
	case <-r.Context().Done():
	}
}
func monitor(w http.ResponseWriter, r *http.Request) {
	if r.Header.Get("Sec-Fetch-Site") != "same-origin" || (r.Method == "POST" && r.Header.Get("Origin") != site) {
		w.WriteHeader(403)
		return
	}
	c, _ := r.Cookie("factory.monitor")
	now := time.Now()
	mu.Lock()
	for k, end := range sessions {
		if now.After(end) {
			delete(sessions, k)
		}
	}
	owner := c != nil && now.Before(sessions[c.Value])
	mu.Unlock()
	cookie := http.Cookie{Name: "factory.monitor", Path: "/api/monitor", Secure: true, HttpOnly: true, SameSite: http.SameSiteStrictMode}
	switch r.Method + " " + r.URL.Path {
	case "GET /api/monitor/admin/settings", "POST /api/monitor/admin/boards":
		if !owner {
			w.WriteHeader(403)
			return
		}
		boardAdmin(w, r)
	case "POST /api/monitor/login":
		var user struct{ Username, Password string }
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&user) != nil || loginName == "" || user.Username != loginName || subtle.ConstantTimeCompare([]byte(user.Password), login) != 1 {
			w.WriteHeader(401)
			return
		}
		var b [32]byte
		if _, err := rand.Read(b[:]); err != nil {
			w.WriteHeader(500)
			return
		}
		cookie.Value = hex.EncodeToString(b[:])
		mu.Lock()
		if c != nil {
			delete(sessions, c.Value)
		}
		sessions[cookie.Value] = now.Add(30 * time.Minute)
		mu.Unlock()
		http.SetCookie(w, &cookie)
		io.WriteString(w, "member")
	case "POST /api/monitor/logout":
		if c != nil {
			mu.Lock()
			delete(sessions, c.Value)
			mu.Unlock()
		}
		cookie.MaxAge = -1
		http.SetCookie(w, &cookie)
		io.WriteString(w, "guest")
	case "GET /api/monitor/history":
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("X-GitHub-History", "enabled")
		w.Header().Set("X-Monitor-Role", "guest")
		if owner {
			w.Header().Set("X-Monitor-Role", "member")
			w.Header().Set("X-Monitor-User", loginName)
			w.Header().Set("X-Board-Admin", "enabled")
		}
		io.WriteString(w, `{"events":[],"calls":[]}`)
	case "GET /api/monitor/activity":
		mu.Lock()
		data, at := activity, updated
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		if time.Since(at) > 60*time.Second {
			io.WriteString(w, `{"admin":false,"state":"Offline","scans":0,"issues":0,"agents":0,"hours":[],"recent":[]}`)
			return
		}
		w.Write(data)
	case "GET /api/monitor/projects":
		name := "index"
		if id := r.URL.Query().Get("issue"); id != "" {
			name = fmtID(id)
		}
		group := "public"
		if owner {
			group = "owner"
		}
		data, err := os.ReadFile(filepath.Join("/srv/factory-dashboard/data", group, name+".json"))
		if err != nil {
			w.WriteHeader(404)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write(data)
	default:
		w.WriteHeader(403)
	}
}
func fmtID(id string) string { h := sha256.Sum256([]byte(id)); return hex.EncodeToString(h[:]) }
func main() {
	access = secret("access")
	signing = secret("signing")
	name, pwd, ok := strings.Cut(strings.ReplaceAll(string(secret("login")), "\r", ""), "\npassword=")
	var prefix bool
	loginName, prefix = strings.CutPrefix(name, "username=")
	if !ok || !prefix || !regexp.MustCompile(`^[A-Za-z0-9_.-]{1,64}$`).MatchString(loginName) || len(pwd) < 24 || strings.Contains(pwd, "\n") {
		log.Fatal("invalid login configuration")
	}
	login = []byte(pwd)
	mux := http.NewServeMux()
	mux.HandleFunc("/api/github/webhook", delivery)
	mux.HandleFunc("/api/github/inbox", consume)
	mux.HandleFunc("/api/boards/sync", syncBoards)
	mux.HandleFunc("/api/monitor/", monitor)
	server := http.Server{Addr: "127.0.0.1:18765", Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		mux.ServeHTTP(w, r)
	}), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 25 * time.Second, IdleTimeout: 45 * time.Second}
	log.Fatal(server.ListenAndServe())
}
