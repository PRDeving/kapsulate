package qemu

import (
	"context"
	"errors"
	"io"
	"path/filepath"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

type Provider struct{}

func (Provider) Name() string { return "qemu" }
func (Provider) Open(node provider.Node) provider.Instance {
	m := &machine{Node: node}
	// External files can change while QEMU is gone. An internal snapshot
	// cannot restore a shared directory or guarantee open inode identities.
	if node.Mode == "empty" {
		return privateMachine{m}
	}
	return m
}

type privateMachine struct{ *machine }

type machine struct {
	provider.Node
	metadata
}

type metadata struct {
	Base   string `json:"base"`
	SHA256 string `json:"sha256"`
}

func (m machine) path(parts ...string) string {
	return filepath.Join(m.Dir, filepath.Join(parts...))
}

func (m machine) Status() (string, error) { return m.qmp("query-status") }

func (m machine) Destroy(ctx context.Context, out io.Writer) error {
	if err := m.Stop(ctx); err != nil {
		return err
	}
	if !files.Regular(m.path("system.qcow2")) {
		return errors.New("invalid disk")
	}
	return runTool(ctx, out, "qemu-img", "check", "-q", "-f", "qcow2", m.path("system.qcow2"))
}
