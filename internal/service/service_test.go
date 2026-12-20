package service

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/PRDeving/kapsulate/internal/local"
)

func TestUninstallDoesNotDestroyData(t *testing.T) {
	root := t.TempDir()
	t.Setenv("KAPSULATE_HOME", root)
	state, err := local.Open()
	env := Manager{State: state}
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(root, "disk")
	if err := os.WriteFile(path, []byte("kept"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(env.marker(), []byte("standalone"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := env.Uninstall(); err != nil {
		t.Fatal(err)
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != "kept" {
		t.Fatal("node removed")
	}
	if env.Mode() != "" {
		t.Fatal("service still installed")
	}
}

func TestSystemdScope(t *testing.T) {
	t.Setenv("KAPSULATE_HOME", filepath.Join(t.TempDir(), "user space%a"))
	state, err := local.Open()
	env := Manager{State: state}
	if err != nil {
		t.Fatal(err)
	}
	unit := env.unitContent("/example/bin/kapsulated")
	for _, s := range []string{"user space%%a", `ExecStart=:"/example/bin/kapsulated"`, "KillMode=process"} {
		if !strings.Contains(unit, s) {
			t.Errorf("missing %q", s)
		}
	}
}
