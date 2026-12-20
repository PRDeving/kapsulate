package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"
)

type releaseTransport func(*http.Request) *http.Response

func (f releaseTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req), nil
}

func TestAgentFromPublicRelease(t *testing.T) {
	h := &host{root: t.TempDir()}
	must(t, os.Mkdir(h.grantPath(""), 0700))
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	must(t, err)
	oldTransport, oldKey := http.DefaultTransport, agentPublicKey
	defer func() { http.DefaultTransport, agentPublicKey = oldTransport, oldKey }()
	agentPublicKey = base64.StdEncoding.EncodeToString(pub)

	const panel = "https://panel.example.org"
	const asset = "https://github.com/PRDeving/kapsulate/releases/download/agent-v1.0.8/kapsulate-agent-linux-amd64"
	const cdn = "https://release-assets.githubusercontent.com/asset"
	const binary = "signed executable"
	const releases = `[
		{"tag_name":"v0.1.25"},
		{"tag_name":"agent-v1.0.11","draft":true},
		{"tag_name":"agent-v1.0.10","prerelease":true},
		{"tag_name":"agent-v1.0.9/../../other"},
		{"tag_name":"agent-v1.0.8"},
		{"tag_name":"agent-v1.0.7"}
	]`
	listing := releases
	redirect := cdn
	signature := string(ed25519.Sign(key, []byte(binary)))
	requests := 0
	http.DefaultTransport = releaseTransport(func(req *http.Request) *http.Response {
		requests++
		res := &http.Response{StatusCode: 200, Header: make(http.Header)}
		var body string
		switch req.URL.String() {
		case releaseAPI + "?per_page=30&page=1":
			body = listing
		case releaseAPI + "?per_page=30&page=2":
			body = releases
		case asset, asset + ".sig":
			res.StatusCode = 302
			res.Header.Set("Location", redirect+strings.TrimPrefix(req.URL.String(), asset))
		case cdn:
			body = binary
		case cdn + ".sig":
			body = signature
		default:
			t.Fatalf("unexpected request to %s", req.URL)
		}
		res.Body = io.NopCloser(strings.NewReader(body))
		return res
	})

	reject := func() {
		t.Helper()
		if _, err := h.agent(context.Background(), panel, "register"); err == nil {
			t.Fatal("accepted invalid agent distribution")
		}
		if _, err := os.Stat(h.grantPath("kapsulate-agent")); !os.IsNotExist(err) {
			t.Fatal("cached an unverified agent")
		}
	}
	listing = "[]"
	reject()
	listing = releases
	for _, redirect = range []string{panel, "http://release-assets.githubusercontent.com/asset", "https://release-assets.githubusercontent.com.other.invalid/asset"} {
		reject()
	}
	redirect = cdn
	signature = strings.Repeat("x", ed25519.SignatureSize)
	reject()
	signature = string(ed25519.Sign(key, []byte(binary)))
	listing = "[" + strings.Repeat(`{"tag_name":"v1"},`, 29) + `{"tag_name":"v2"}]`
	requests = 0
	for range 2 {
		cmd, err := h.agent(context.Background(), panel, "register")
		must(t, err)
		if cmd.Args[2] != panel || requests != 6 {
			t.Fatalf("registration args %v, made %d requests including cache hits", cmd.Args, requests)
		}
	}
}
