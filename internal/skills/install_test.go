package skills

import (
	"os"
	"path/filepath"
	"testing"
)

func TestUpgradeManagedSkill(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	dst := filepath.Join(home, ".claude", "skills", "kapsulate")
	must(t, os.MkdirAll(dst, 0700))
	old := filepath.Join(dst, "obsolete")
	must(t, os.WriteFile(old, []byte("previous version"), 0600))
	sum, err := digest(dst)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(dst, marker), []byte(sum), 0600))

	must(t, install(filepath.Dir(dst), os.DirFS("../../skills/kapsulate")))
	if _, err := os.Stat(old); !os.IsNotExist(err) || !managed(dst) {
		t.Fatal("expected a complete replacement of the previous managed version")
	}
	if _, err := os.Stat(filepath.Join(home, ".agents")); !os.IsNotExist(err) {
		t.Fatal("unexpected installation for agents")
	}
	files, err := filepath.Glob(filepath.Join(dst, "scripts", "*.sh"))
	must(t, err)
	if len(files) == 0 {
		t.Fatal("missing scripts")
	}
	for _, path := range files {
		info, err := os.Stat(path)
		must(t, err)
		if info.Mode()&0100 == 0 {
			t.Fatalf("script is not executable: %s", path)
		}
	}
}

func TestPreserveCustomSkills(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	agents := filepath.Join(home, ".agents", "skills", "kapsulate")
	claude := filepath.Join(home, ".claude", "skills", "kapsulate")
	must(t, os.MkdirAll(filepath.Dir(agents), 0700))
	must(t, os.MkdirAll(claude, 0700))
	must(t, os.Symlink(claude, agents))
	must(t, install(filepath.Dir(agents), os.DirFS("../../skills/kapsulate")))
	must(t, install(filepath.Dir(claude), os.DirFS("../../skills/kapsulate")))
	if _, err := os.Lstat(filepath.Join(claude, "SKILL.md")); !os.IsNotExist(err) {
		t.Fatal("changed an unmanaged directory")
	}
	if target, err := os.Readlink(agents); err != nil || target != claude {
		t.Fatal("replaced a user-managed symlink")
	}
}

func TestPreserveAddedFiles(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	must(t, install(filepath.Join(os.Getenv("HOME"), ".agents", "skills"), os.DirFS("../../skills/kapsulate")))
	dst := filepath.Join(os.Getenv("HOME"), ".agents", "skills", "kapsulate")
	added := filepath.Join(dst, "custom")
	must(t, os.WriteFile(added, []byte("personal"), 0600))
	must(t, install(filepath.Join(os.Getenv("HOME"), ".agents", "skills"), os.DirFS("../../skills/kapsulate")))
	data, err := os.ReadFile(added)
	must(t, err)
	if string(data) != "personal" {
		t.Fatal("lost custom file")
	}
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
