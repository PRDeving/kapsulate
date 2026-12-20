package main

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/delegation"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

// Release configuration is compiled into the daemon. A local installation
// never downloads or starts an extension without explicit registration.
var agentOrigin, agentPublicKey string

func verifyAgent(binary, signature []byte) error {
	key, err := base64.StdEncoding.DecodeString(agentPublicKey)
	if err != nil || len(key) != ed25519.PublicKeySize || !ed25519.Verify(key, binary, signature) {
		return errors.New("agent signature verification failed")
	}
	return nil
}

func (h *host) agent(ctx context.Context, install bool, args ...string) (*exec.Cmd, error) {
	path := h.grantPath("kapsulate-agent")
	binary, err := os.ReadFile(path)
	sig, signErr := os.ReadFile(path + ".sig")
	if install && (err != nil || signErr != nil || verifyAgent(binary, sig) != nil) {
		origin, err := url.Parse(agentOrigin)
		if err != nil || origin.Scheme != "https" || origin.Hostname() == "" || origin.User != nil || origin.Path != "" || origin.RawQuery != "" || origin.Fragment != "" || agentPublicKey == "" {
			return nil, errors.New("agent distribution is not configured in this build")
		}
		client := http.Client{Timeout: 2 * time.Minute, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
		get := func(suffix string, max int64) ([]byte, error) {
			req, err := http.NewRequestWithContext(ctx, "GET", agentOrigin+"/downloads/kapsulate-agent-linux-amd64"+suffix, nil)
			if err != nil {
				return nil, err
			}
			res, err := client.Do(req)
			if err != nil {
				return nil, err
			}
			defer res.Body.Close()
			if res.StatusCode != 200 {
				return nil, fmt.Errorf("agent download: %s", res.Status)
			}
			data, err := io.ReadAll(io.LimitReader(res.Body, max+1))
			if int64(len(data)) > max {
				return nil, errors.New("agent download too large")
			}
			return data, err
		}
		binary, err = get("", 64<<20)
		if err != nil {
			return nil, err
		}
		sig, err = get(".sig", ed25519.SignatureSize)
		if err != nil {
			return nil, err
		}
		if err = verifyAgent(binary, sig); err != nil {
			return nil, err
		}
		if err = files.WritePrivate(path+".sig", sig); err != nil {
			return nil, err
		}
		if err = files.WritePrivate(path, binary); err != nil {
			return nil, err
		}
		if err = os.Chmod(path, 0700); err != nil {
			return nil, err
		}
	}
	if !files.Regular(path) || verifyAgent(binary, sig) != nil {
		return nil, errors.New("missing or unverified agent")
	}
	cmd := exec.CommandContext(ctx, path, args...)
	cmd.Dir = h.root
	cmd.Env = []string{"KAPSULATE_HOME=" + h.root}
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGKILL}
	cmd.Stderr = os.Stderr
	return cmd, nil
}

func (h *host) pair(ctx context.Context, op local.Operation, out io.Writer, send func(string) error) error {
	if err := op.Validate(); err != nil {
		return err
	}
	if !h.pairing.TryLock() {
		return errors.New("pairing already in progress")
	}
	defer h.pairing.Unlock()
	if err := files.PrivateDir(h.grantPath("")); err != nil {
		return err
	}
	lock, err := files.LockDir(h.grantPath(""))
	if err != nil {
		return err
	}
	defer lock.Close()
	if _, err := h.registration(); !os.IsNotExist(err) {
		return errors.New("host already linked or invalid registration")
	}
	ctx, cancel := context.WithTimeout(ctx, 8*time.Minute)
	defer cancel()
	cmd, err := h.agent(ctx, true, "register", op.Name)
	if err != nil {
		return err
	}
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	dec := json.NewDecoder(io.LimitReader(pipe, 8192))
	var prompt delegation.Question
	var link registration
	if err = dec.Decode(&prompt); err == nil {
		var raw []byte
		raw, err = json.Marshal(prompt)
		if err == nil {
			err = send(string(raw))
		}
		if err == nil {
			err = dec.Decode(&link)
		}
	}
	if err != nil {
		cancel()
	}
	result := cmd.Wait()
	if err != nil || result != nil || link.Name != op.Name || !hostspec.IsUUID(link.ID) {
		return errors.New("registration rejected, interrupted or expired")
	}
	if err = files.WriteJSON(h.grantPath("host.json"), link); err != nil {
		h.removeAgentLink(ctx, link.ID)
		return err
	}
	h.notifyLinkChange()
	fmt.Fprintf(out, "Host linked: %s (%s)\n", link.Name, link.ID)
	return nil
}

func (h *host) removeAgentLink(ctx context.Context, id string) error {
	cmd, err := h.agent(ctx, false, "unregister", id)
	if err != nil {
		return err
	}
	return cmd.Run()
}

// Supervision follows the user service, including standalone installations.
// Never restart a child after the local grant has been withdrawn.
func (h *host) syncHost(ctx context.Context) {
	for ctx.Err() == nil {
		cfg, err := h.registration()
		if err == nil {
			err = h.serveAgent(ctx, cfg.ID)
			if err != nil && ctx.Err() == nil {
				fmt.Fprintln(os.Stderr, "Agent:", err)
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-h.linkChanged:
		case <-time.After(3 * time.Second):
		}
	}
}
func (h *host) serveAgent(ctx context.Context, id string) error {
	dir, err := os.MkdirTemp("", "kapsulate-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	path := filepath.Join(dir, "local.sock")
	child, cancel := context.WithCancel(ctx)
	defer cancel()
	cmd, err := h.agent(child, false, "serve", id, path)
	if err != nil {
		return err
	}
	if err = h.authorize(id, ""); err != nil {
		return err
	}
	listener, err := h.listenAgent(child, path, id)
	if err != nil {
		return err
	}
	defer listener.Close()
	if err = cmd.Start(); err != nil {
		return err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	for {
		select {
		case <-child.Done():
			return <-done
		case err := <-done:
			return err
		case <-h.linkChanged:
			if h.authorize(id, "") != nil {
				cancel()
				<-done
				return nil
			}
		}
	}
}
