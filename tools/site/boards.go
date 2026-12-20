package main

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"time"
)

type modelOption struct {
	ID    string `json:"id"`
	Label string `json:"label"`
}
type choice struct {
	Name   string `json:"name"`
	Model  string `json:"model"`
	Effort string `json:"effort"`
}
type agent struct {
	choice
	Role    string        `json:"role"`
	Options []modelOption `json:"options"`
}
type identity struct {
	Organization string `json:"organization"`
	Project      int    `json:"project"`
	Revision     int    `json:"revision"`
	Mode         string `json:"mode"`
	Polling      bool   `json:"polling"`
}
type preferences struct {
	Minutes     int `json:"minutes"`
	Concurrency int `json:"concurrency"`
}
type board struct {
	identity
	preferences
	Title   string  `json:"title"`
	Label   string  `json:"label"`
	Enabled bool    `json:"enabled"`
	Busy    bool    `json:"busy"`
	Queued  bool    `json:"queued"`
	Next    int64   `json:"next"`
	Agents  []agent `json:"agents"`
}
type state struct {
	Capacity int     `json:"capacity"`
	Boards   []board `json:"boards"`
}
type change struct {
	identity
	preferences
	Action string   `json:"action"`
	Agents []choice `json:"agents,omitempty"`
}
type pendingChange struct {
	request change
	id      string
	sent    bool
	done    chan bool
}

var boards struct {
	sync.Mutex
	at      time.Time
	current state
	pending *pendingChange
}

func validChange(s state, c change) bool {
	for _, b := range s.Boards {
		if b.Project != c.Project || !strings.EqualFold(b.Organization, c.Organization) {
			continue
		}
		if c.Action == "stop" {
			return b.Enabled
		}
		if b.identity != c.identity {
			return false
		}
		if c.Action == "start" {
			return !b.Polling && !b.Busy && !b.Queued
		}
		if c.Action != "configure" || c.Minutes < 1 || c.Minutes > 1440 || c.Concurrency < 1 || c.Concurrency > s.Capacity || len(c.Agents) != len(b.Agents) {
			return false
		}
		for i, a := range c.Agents {
			if a.Name != b.Agents[i].Name || (a.Effort != "Light" && a.Effort != "Medium" && a.Effort != "High") {
				return false
			}
			allowed := false
			for _, opt := range b.Agents[i].Options {
				if opt.ID == a.Model {
					allowed = true
				}
			}
			if !allowed {
				return false
			}
		}
		return true
	}
	return false
}

// The site holds one short-lived change. Never persist or replay a start after disconnect.
func boardAdmin(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	var c change
	if r.Method == "POST" {
		if r.Header.Get("X-Factory-Admin") != "1" || r.Header.Get("Content-Type") != "application/json" {
			w.WriteHeader(403)
			return
		}
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&c) != nil {
			w.WriteHeader(400)
			return
		}
	}
	boards.Lock()
	if time.Since(boards.at) > 15*time.Second {
		boards.Unlock()
		w.WriteHeader(503)
		return
	}
	if r.Method == "GET" {
		current := boards.current
		boards.Unlock()
		json.NewEncoder(w).Encode(current)
		return
	}
	if boards.pending != nil || !validChange(boards.current, c) {
		boards.Unlock()
		w.WriteHeader(409)
		return
	}
	var nonce [16]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		boards.Unlock()
		w.WriteHeader(503)
		return
	}
	p := &pendingChange{request: c, id: fmt.Sprintf("%x-%x-%x-%x-%x", nonce[:4], nonce[4:6], nonce[6:8], nonce[8:10], nonce[10:]), done: make(chan bool, 1)}
	boards.pending = p
	boards.Unlock()
	defer func() {
		boards.Lock()
		if boards.pending == p {
			boards.pending = nil
		}
		boards.Unlock()
	}()
	select {
	case <-r.Context().Done():
		return
	case <-time.After(15 * time.Second):
		w.WriteHeader(504)
	case ok := <-p.done:
		if !ok {
			w.WriteHeader(409)
			return
		}
		boards.Lock()
		current := boards.current
		boards.Unlock()
		json.NewEncoder(w).Encode(current)
	}
}

func syncBoards(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || len(access) < 32 || subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+string(access))) != 1 {
		w.WriteHeader(403)
		return
	}
	var report struct {
		state
		Ack      string `json:"ack"`
		Accepted bool   `json:"accepted"`
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&report) != nil || report.Capacity < 1 || report.Boards == nil {
		w.WriteHeader(400)
		return
	}
	boards.Lock()
	boards.current = report.state
	boards.at = time.Now()
	p := boards.pending
	if p == nil || p.sent {
		if p != nil && report.Ack == p.id {
			boards.pending = nil
			p.done <- report.Accepted
		}
		boards.Unlock()
		w.WriteHeader(204)
		return
	}
	p.sent = true
	boards.Unlock()
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(struct {
		change
		ID string `json:"id"`
	}{p.request, p.id})
}
