// Package skills installs the host skill bundled with this CLI build.
package skills

import (
	"crypto/sha256"
	"embed"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"

	"golang.org/x/sys/unix"
)

//go:embed kapsulate/SKILL.md kapsulate/agents/*.yaml kapsulate/references/*.md kapsulate/scripts/*.sh kapsulate/scripts/*.bash
var bundle embed.FS

const marker = ".kapsulate.sha256"

// Install works without a running daemon or a checkout.
func Install(target string) error {
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	if !filepath.IsAbs(home) {
		return errors.New("skill installation requires an absolute home directory")
	}
	copyTo := func(agent string) error {
		return install(filepath.Join(home, "."+agent, "skills"))
	}
	switch target {
	case "agents", "claude":
		return copyTo(target)
	case "both":
		return errors.Join(copyTo("agents"), copyTo("claude"))
	default:
		return errors.New("expected skill target both, agents or claude")
	}
}

func install(parent string) error {
	if err := os.MkdirAll(parent, 0700); err != nil {
		return err
	}
	dst := filepath.Join(parent, "kapsulate")
	stage, err := os.MkdirTemp(parent, ".kapsulate-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	src, err := fs.Sub(bundle, "kapsulate")
	if err != nil {
		return err
	}
	if err := os.CopyFS(stage, src); err != nil {
		return err
	}
	// embed.FS does not preserve the executable bit.
	scripts, err := fs.Glob(src, "scripts/*.sh")
	if err != nil {
		return err
	}
	for _, name := range scripts {
		if err := os.Chmod(filepath.Join(stage, name), 0755); err != nil {
			return err
		}
	}
	sum, err := digest(stage)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(stage, marker), []byte(sum), 0600); err != nil {
		return err
	}

	// Never merge trees or follow a pre-existing skill symlink. An exchange
	// keeps a complete copy visible throughout an update.
	flags := uint(unix.RENAME_NOREPLACE)
	if info, err := os.Lstat(dst); err == nil {
		if !info.IsDir() || !managed(dst) {
			fmt.Fprintf(os.Stderr, "Skipped existing or modified skill at %s. Left it unchanged.\n", dst)
			return nil
		}
		flags = unix.RENAME_EXCHANGE
	} else if !os.IsNotExist(err) {
		return err
	}
	if err := unix.Renameat2(unix.AT_FDCWD, stage, unix.AT_FDCWD, dst, flags); err != nil {
		return fmt.Errorf("install skill at %s: %w", dst, err)
	}
	fmt.Printf("Installed Kapsulate skill in %s\n", dst)
	return nil
}

func managed(dir string) bool {
	path := filepath.Join(dir, marker)
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() {
		return false
	}
	expected, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	actual, err := digest(dir)
	return err == nil && actual == string(expected)
}

// Include the whole tree so edits, added files and mode changes are preserved.
func digest(dir string) (string, error) {
	h := sha256.New()
	err := fs.WalkDir(os.DirFS(dir), ".", func(name string, entry fs.DirEntry, err error) error {
		if err != nil || name == "." || name == marker {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		fmt.Fprintf(h, "%q %o\n", name, info.Mode())
		if entry.IsDir() {
			return nil
		}
		if !info.Mode().IsRegular() {
			return fmt.Errorf("unexpected file type at %s", name)
		}
		data, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			return err
		}
		fmt.Fprintf(h, "%x\n", sha256.Sum256(data))
		return nil
	})
	return fmt.Sprintf("%x\n", h.Sum(nil)), err
}
