package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
)

func TestPublishedManifest(t *testing.T) {
	data, err := os.ReadFile("../manifest.yml")
	must(t, err)
	sig, err := os.ReadFile("../manifest.yml.sig")
	must(t, err)
	_, err = verifyManifest(data, sig, manifestKey)
	must(t, err)
}

func TestDashboardDiscovery(t *testing.T) {
	h := &host{root: t.TempDir()}
	must(t, os.Mkdir(h.grantPath(""), 0700))
	pub, secret, err := ed25519.GenerateKey(rand.Reader)
	must(t, err)
	oldURL, oldKey := manifestURL, manifestKey
	defer func() { manifestURL, manifestKey = oldURL, oldKey }()
	manifestKey = base64.StdEncoding.EncodeToString(pub)
	const initial = "version: 1\nrevision: 2\ncloud:\n  url: http://127.0.0.1:8787\n"
	check := func(body, signed, want, reason string) {
		t.Helper()
		sig := base64.StdEncoding.EncodeToString(ed25519.Sign(secret, []byte(signed)))
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			switch r.URL.Path {
			case "/manifest.yml":
				w.Write([]byte(body))
			case "/manifest.yml.sig":
				w.Write([]byte(sig))
			default:
				http.NotFound(w, r)
			}
		}))
		defer server.Close()
		manifestURL = server.URL + "/manifest.yml"
		got, err := h.dashboard(context.Background())
		if got != want || (reason == "" && err != nil) || (reason != "" && (err == nil || !strings.Contains(err.Error(), reason))) {
			t.Fatalf("dashboard = %q, %v, want %q and error containing %q", got, err, want, reason)
		}
	}
	check(initial, initial, "http://127.0.0.1:8787", "")
	check(initial, initial, "http://127.0.0.1:8787", "")
	changed := strings.ReplaceAll(initial, "8787", "8888")
	check(changed, initial, "", "signature")
	check(changed, changed, "", "conflicting")
	next := "version: 1\nrevision: 3\ncloud:\n  url: https://panel.example.org\n"
	check(next, next, "https://panel.example.org", "")
	check(initial, initial, "", "outdated")
	for _, invalid := range []string{
		strings.ReplaceAll(initial, "version: 1", "version: 2"),
		strings.ReplaceAll(initial, "127.0.0.1", "example.org"),
		strings.ReplaceAll(initial, "8787", "8787@example.org"),
		strings.ReplaceAll(initial, "8787", "65536"),
		initial + "extra: true\n", initial + "---\n" + initial,
	} {
		check(invalid, invalid, "", "invalid dashboard manifest")
	}
}
