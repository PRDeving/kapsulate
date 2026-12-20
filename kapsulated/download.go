package main

import (
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"time"
)

const (
	agentFile        = "kapsulate-agent-linux-amd64"
	releaseAPI       = "https://api.github.com/repos/PRDeving/kapsulate/releases"
	releaseDownloads = "https://github.com/PRDeving/kapsulate/releases/download/"
)

var agentTag = regexp.MustCompile(`^agent-v1[.]0[.][0-9]+$`)
var testDownloadOrigin string

// Resolve both files from one published agent tag. The repository's latest
// release belongs to the host installer. Never follow URLs supplied by the API.
func agentURL(ctx context.Context) (string, error) {
	if manifestURL == "local" {
		if testDownloadOrigin == "" {
			return "", errors.New("local agent fixture is missing")
		}
		return testDownloadOrigin + "/downloads/" + agentFile, nil
	}
	const pageSize = 30
	for page := 1; ; page++ {
		address := fmt.Sprintf("%s?per_page=%d&page=%d", releaseAPI, pageSize, page)
		data, err := download(ctx, address, 4<<20)
		if err != nil {
			return "", err
		}
		var releases []struct {
			Tag        string `json:"tag_name"`
			Draft      bool
			Prerelease bool
		}
		if err := json.Unmarshal(data, &releases); err != nil {
			return "", fmt.Errorf("list agent releases: %w", err)
		}
		for _, release := range releases {
			if !release.Draft && !release.Prerelease && agentTag.MatchString(release.Tag) {
				return releaseDownloads + release.Tag + "/" + agentFile, nil
			}
		}
		if len(releases) < pageSize {
			return "", errors.New("no stable agent-v1.0 release found in PRDeving/kapsulate")
		}
	}
}

func downloadAgent(ctx context.Context) ([]byte, []byte, error) {
	address, err := agentURL(ctx)
	if err != nil {
		return nil, nil, err
	}
	binary, err := fetchBytes(ctx, address, 64<<20, releaseRedirect)
	if err != nil {
		return nil, nil, err
	}
	signature, err := fetchBytes(ctx, address+".sig", ed25519.SignatureSize, releaseRedirect)
	return binary, signature, err
}

func releaseRedirect(next *http.Request, via []*http.Request) error {
	u := next.URL
	if len(via) != 1 || via[0].URL.Host != "github.com" || u.Scheme != "https" ||
		u.Host != "release-assets.githubusercontent.com" || u.User != nil {
		return http.ErrUseLastResponse
	}
	return nil
}

// Signed manifests and release metadata must come directly from their pinned origins.
func download(ctx context.Context, address string, limit int64) ([]byte, error) {
	return fetchBytes(ctx, address, limit, func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	})
}

func fetchBytes(ctx context.Context, address string, limit int64, checkRedirect func(*http.Request, []*http.Request) error) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return nil, err
	}
	client := http.Client{Timeout: 2 * time.Minute, CheckRedirect: checkRedirect}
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
