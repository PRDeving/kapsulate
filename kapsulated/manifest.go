package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	files "github.com/PRDeving/kapsulate/pkg/state"
	"gopkg.in/yaml.v3"
)

// Pin the verification key independently of everything we download. Only the
// isolated development build reads a local copy or overrides the download site.
var manifestKey = "7vbXN/DNM8LuveYNY7TKt2RprUBYr1OvmruzU7sXawU="
var manifestURL = "https://raw.githubusercontent.com/PRDeving/kapsulate/signed-manifest/manifest.yml"
var testDownloadOrigin string

type panelManifest struct {
	Revision uint64
	Cloud    struct{ URL string }
}

func download(ctx context.Context, address string, limit int64) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return nil, err
	}
	client := http.Client{Timeout: 2 * time.Minute, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("download %s: %s", address, res.Status)
	}
	data, err := io.ReadAll(io.LimitReader(res.Body, limit+1))
	if int64(len(data)) > limit {
		return nil, errors.New("download too large")
	}
	return data, err
}

func validOrigin(raw string) bool {
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() == "" || raw != u.Scheme+"://"+u.Host || strings.HasSuffix(raw, ":") {
		return false
	}
	if u.Port() != "" {
		port, err := strconv.ParseUint(u.Port(), 10, 16)
		if err != nil || port == 0 {
			return false
		}
	}
	return u.Scheme == "https" || u.Scheme == "http" && (u.Hostname() == "127.0.0.1" || u.Hostname() == "::1")
}

func verifyManifest(data, encoded []byte, pinnedKey string) (panelManifest, error) {
	var m panelManifest
	key, err := base64.StdEncoding.Strict().DecodeString(pinnedKey)
	if err != nil || len(key) != ed25519.PublicKeySize {
		return m, errors.New("invalid manifest key")
	}
	sig, err := base64.StdEncoding.Strict().DecodeString(string(encoded))
	if err != nil || !ed25519.Verify(key, data, sig) {
		return m, errors.New("invalid manifest signature")
	}
	return parseManifest(data)
}

func parseManifest(data []byte) (panelManifest, error) {
	var m panelManifest
	if len(data) > 8192 {
		return m, errors.New("dashboard manifest too large")
	}
	dec := yaml.NewDecoder(bytes.NewReader(data))
	dec.KnownFields(true)
	if dec.Decode(&m) != nil || dec.Decode(new(any)) != io.EOF ||
		m.Revision == 0 || !validOrigin(m.Cloud.URL) {
		return panelManifest{}, errors.New("invalid dashboard manifest")
	}
	return m, nil
}

// The caller holds the registration directory lock. Keep the highest verified
// revision across unlinking, including its digest to detect revision reuse.
func (h *host) dashboard(ctx context.Context) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	get := func(suffix string, limit int64) ([]byte, error) {
		if manifestURL == "local" {
			return os.ReadFile(h.grantPath("manifest.yml" + suffix))
		}
		return download(ctx, manifestURL+suffix, limit)
	}
	data, err := get("", 8192)
	if err != nil {
		return "", err
	}
	sig, err := get(".sig", 128)
	if err != nil {
		return "", err
	}
	m, err := verifyManifest(data, sig, manifestKey)
	if err != nil {
		return "", err
	}
	type stamp struct {
		Revision uint64
		Digest   [32]byte
	}
	path := h.grantPath("manifest-state.json")
	next := stamp{m.Revision, sha256.Sum256(data)}
	var last stamp
	if err := files.ReadJSON(path, &last); err != nil && !os.IsNotExist(err) {
		return "", err
	}
	if last != next {
		if m.Revision <= last.Revision {
			return "", errors.New("outdated or conflicting dashboard manifest")
		}
		if err := files.WriteJSON(path, next); err != nil {
			return "", err
		}
	}
	return m.Cloud.URL, nil
}
