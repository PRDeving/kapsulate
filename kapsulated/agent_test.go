package main

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"testing"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	"github.com/PRDeving/kapsulate/pkg/delegation"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func TestAgentVerification(t *testing.T) {
	pub, key, err := ed25519.GenerateKey(nil)
	must(t, err)
	previous := agentPublicKey
	defer func() { agentPublicKey = previous }()
	agentPublicKey = base64.StdEncoding.EncodeToString(pub)
	sig := ed25519.Sign(key, []byte("original"))
	must(t, verifyAgent([]byte("original"), sig))
	if verifyAgent([]byte("changed"), sig) == nil || verifyAgent([]byte("original"), nil) == nil {
		t.Fatal("untrusted agent")
	}
}

type isolatedDriver struct{}

func (isolatedDriver) Name() string { return "test" }
func (isolatedDriver) Open(n provider.Node) provider.Instance {
	return &testDriver{name: "test", node: n}
}

func TestDelegatedLifecycleAndOfflineRevocation(t *testing.T) {
	root := t.TempDir()
	h := newHost(filepath.Join(root, "state"), isolatedDriver{})
	m := fixtureMachine(t, h, filepath.Join(root, "project"), hostspec.NewUUID())
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	h.power.ctx = ctx
	defer func() { cancel(); h.power.wg.Wait() }()
	must(t, files.PrivateDir(h.grantPath("")))
	id := hostspec.NewUUID()
	must(t, files.WriteJSON(h.grantPath("host.json"), registration{ID: id}))
	path := filepath.Join(root, "agent")
	l, err := h.listenAgent(ctx, path, id)
	must(t, err)
	defer l.Close()
	call := func(cmd job) (delegation.Response, error) {
		conn, err := net.Dial("unix", path)
		must(t, err)
		defer conn.Close()
		cmd.ID = m.UUID
		cmd.Request = hostspec.NewUUID()
		must(t, json.NewEncoder(conn).Encode(delegation.Request{Method: "execute", Command: cmd}))
		var r delegation.Response
		err = json.NewDecoder(conn).Decode(&r)
		return r, err
	}
	for _, cmd := range []job{{Action: "ssh"}, {Action: "power", Policy: "unknown"}, {Action: "resize", Resources: hostspec.Resources{StorageMiB: 1}}} {
		r, err := call(cmd)
		must(t, err)
		if r.Error == "" {
			t.Fatal("unexpected success", cmd)
		}
	}
	for _, cmd := range []job{{Action: "power", Policy: "manual"}, {Action: "resize", Resources: hostspec.Resources{CPU: 4}, Restart: true}, {Action: "restart"}, {Action: "destroy"}} {
		r, err := call(cmd)
		must(t, err)
		if r.Error != "" {
			t.Fatal(cmd, r)
		}
	}
	if _, err := os.Stat(m.dir); !os.IsNotExist(err) {
		t.Fatal("disk retained")
	}
	must(t, h.unlinkRevoked(id))
	if _, err := call(job{Action: "stop"}); err == nil {
		t.Fatal("revoked socket accepted request")
	}
}
