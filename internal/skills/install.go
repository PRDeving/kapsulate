// Package skills fetches and installs the current host skill from the public repository.
package skills

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"time"

	"golang.org/x/sys/unix"
)

const repository = "https://github.com/PRDeving/kapsulate.git"
const marker = ".kapsulate.sha256"

// Install fetches one snapshot per invocation, even when updating both clients.
func Install(target string) error {
	if target != "agents" && target != "claude" && target != "both" {
		return errors.New("expected skill target both, agents or claude")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	if !filepath.IsAbs(home) {
		return errors.New("skill installation requires an absolute home directory")
	}
	tmp, err := os.MkdirTemp("", "kapsulate-skill-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	src, err := fetch(tmp)
	if err != nil {
		return err
	}
	copyTo := func(agent string) error {
		return install(filepath.Join(home, "."+agent, "skills"), src)
	}
	if target == "both" {
		return errors.Join(copyTo("agents"), copyTo("claude"))
	}
	return copyTo(target)
}

func fetch(dir string) (fs.FS, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	git := func(args ...string) error {
		cmd := exec.CommandContext(ctx, "git", append([]string{"-c", "core.hooksPath=/dev/null"}, args...)...)
		cmd.Dir = dir
		cmd.Env = append(os.Environ(), "GIT_TERMINAL_PROMPT=0")
		cmd.Stderr = os.Stderr
		return cmd.Run()
	}

	// Pin HEAD before checking out the skill. No other blobs are needed.
	if err := git("clone", "--quiet", "--depth=1", "--filter=blob:none", "--no-tags",
		"--no-checkout", "--branch=main", repository, "."); err != nil {
		return nil, fmt.Errorf("fetch Kapsulate skill from main: %w", err)
	}
	if err := git("checkout", "--quiet", "HEAD", "--", "skills/kapsulate"); err != nil {
		return nil, fmt.Errorf("check out skills/kapsulate: %w", err)
	}
	root := filepath.Join(dir, "skills", "kapsulate")
	info, err := os.Lstat(root)
	if err != nil || !info.IsDir() {
		return nil, errors.New("missing skills/kapsulate directory")
	}
	src := os.DirFS(root)
	entry, err := fs.Stat(src, "SKILL.md")
	if err != nil || !entry.Mode().IsRegular() || entry.Size() == 0 {
		return nil, errors.New("missing or empty SKILL.md in skills/kapsulate")
	}
	return src, nil
}

func install(parent string, src fs.FS) error {
	if err := os.MkdirAll(parent, 0700); err != nil {
		return err
	}
	dst := filepath.Join(parent, "kapsulate")
	stage, err := os.MkdirTemp(parent, ".kapsulate-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	if err := os.CopyFS(stage, src); err != nil {
		return err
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
