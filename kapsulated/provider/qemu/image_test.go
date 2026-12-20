package qemu

import (
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"

	files "github.com/PRDeving/kapsulate/pkg/state"
)

func TestPullOnceAcrossHostsAndCheckOfflineCache(t *testing.T) {
	const image = "test-runtime"
	digest := sha256.Sum256([]byte(image))
	var downloads atomic.Int32
	release := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/" + runtimeFile + ".sha256":
			fmt.Fprintf(w, "%x  %s\n", digest, runtimeFile)
		case "/" + runtimeFile:
			downloads.Add(1)
			fmt.Fprint(w, image)
		default:
			http.NotFound(w, r)
		}
	}))
	defer release.Close()
	t.Setenv("KAPSULATE_IMAGES", t.TempDir())
	t.Setenv("KAPSULATE_RUNTIME_URL", release.URL)
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, _, err := pinBase(context.Background(), io.Discard, ""); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
	release.Close()
	if downloads.Load() != 1 {
		t.Fatalf("downloaded %d times", downloads.Load())
	}
	path, _, err := pinBase(context.Background(), io.Discard, "")
	must(t, err)
	b, err := os.ReadFile(path)
	must(t, err)
	if string(b) != image || filepath.Base(path) != runtimeFile {
		t.Fatalf("bad cached image %q", path)
	}
	must(t, os.Chmod(path, 0600))
	must(t, os.WriteFile(path, []byte("altered"), 0600))
	if _, _, err = pinBase(context.Background(), io.Discard, ""); err == nil {
		t.Fatal("accepted altered cache")
	}
}

func TestRejectInvalidDownloadsAndLeaveNoCache(t *testing.T) {
	for _, test := range []struct {
		name, manifest string
		status         int
	}{
		{"missing release", "", 404},
		{"wrong filename", fmt.Sprintf("%064d  ../other", 0), 200},
		{"invalid digest", "bad  " + runtimeFile, 200},
		{"corrupt image", fmt.Sprintf("%064d  %s", 0, runtimeFile), 200},
	} {
		t.Run(test.name, func(t *testing.T) {
			dir := t.TempDir()
			t.Setenv("KAPSULATE_IMAGES", dir)
			s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(test.status)
				if r.URL.Path == "/"+runtimeFile {
					fmt.Fprint(w, "corrupt")
					return
				}
				fmt.Fprint(w, test.manifest)
			}))
			defer s.Close()
			t.Setenv("KAPSULATE_RUNTIME_URL", s.URL)
			if _, _, err := pinBase(context.Background(), io.Discard, ""); err == nil {
				t.Fatal("unexpected success")
			}
			files, err := os.ReadDir(dir)
			must(t, err)
			if len(files) != 0 {
				t.Fatal(files)
			}
		})
	}
}

func TestNoInsecureRemoteRuntime(t *testing.T) {
	for _, u := range []string{"http://example.org/disk", "file:///tmp/disk", "https://user:token@example.org/disk"} {
		if fetch(context.Background(), u, io.Discard, 1) == nil {
			t.Errorf("accepted %q", u)
		}
	}
}

func TestDifferentialDisksPinOneIndependentBase(t *testing.T) {
	for _, tool := range []string{"qemu-img", "qemu-io"} {
		if _, err := exec.LookPath(tool); err != nil {
			t.Skip("requires qemu-utils")
		}
	}
	t.Setenv("KAPSULATE_IMAGES", filepath.Join(t.TempDir(), "cache with spaces"))
	ctx := context.Background()
	source := filepath.Join(t.TempDir(), "development.qcow2")
	must(t, runTool(ctx, os.Stderr, "qemu-img", "create", "-q", "-f", "qcow2", source, "4M"))
	ioCommand := func(path, command string) {
		t.Helper()
		output, err := exec.Command("qemu-io", "-f", "qcow2", "-c", command, path).CombinedOutput()
		if err != nil {
			t.Fatalf("%v: %s", err, output)
		}
	}
	ioCommand(source, "write -P 23 0 4k")
	makeMachine := func() machine {
		m := machine{}
		m.Dir = filepath.Join(t.TempDir(), "host")
		must(t, os.Mkdir(m.Dir, 0700))
		m.Resources.StorageMiB = 8
		path, digest, err := pinBase(ctx, io.Discard, source)
		must(t, err)
		m.Base, m.SHA256 = path, digest
		must(t, checkDiskSize(ctx, path, 8))
		must(t, m.createDisk(ctx, os.Stderr))
		must(t, m.verifyDisk(ctx))
		return m
	}
	a, b := makeMachine(), makeMachine()
	if a.Base != b.Base || a.Base == source {
		t.Fatal("base not shared or not pinned")
	}
	if checkDiskSize(ctx, a.Base, 2) == nil || checkDiskSize(ctx, a.path("system.qcow2"), 8) == nil {
		t.Fatal("accepted too small a disk or a nested backing chain")
	}
	ioCommand(a.path("system.qcow2"), "write -P 42 0 4k")
	must(t, files.WriteJSON(a.path("qemu.json"), a.metadata))
	next := a.Resources
	next.StorageMiB = 12
	must(t, a.Resize(ctx, next, os.Stderr))
	// Retry between growing the overlay and committing the updated registry.
	must(t, a.Resize(ctx, next, os.Stderr))
	old := a.Resources
	a.Resources = next
	must(t, a.verifyDisk(ctx))
	must(t, b.verifyDisk(ctx))
	if a.Resize(ctx, old, os.Stderr) == nil {
		t.Fatal("shrunk disk")
	}
	ioCommand(source, "write -P 10 0 4k")
	c := makeMachine()
	if a.Base == c.Base {
		t.Fatal("overwrote the first base")
	}
	must(t, os.Remove(source))
	ioCommand(a.path("system.qcow2"), "read -P 42 0 4k")
	must(t, os.RemoveAll(a.Dir))
	must(t, b.verifyDisk(ctx))
	ioCommand(b.path("system.qcow2"), "read -P 23 0 4k")
	ioCommand(c.path("system.qcow2"), "read -P 10 0 4k")
	shared := b
	shared.Mode, shared.Source = "fs", filepath.Dir(filepath.Dir(b.Base))
	if shared.verifyDisk(ctx) == nil {
		t.Fatal("shared the base store with a guest")
	}
	wrong := b
	wrong.metadata = c.metadata
	if wrong.verifyDisk(ctx) == nil {
		t.Fatal("accepted a different backing file")
	}
	must(t, os.Chmod(b.Base, 0600))
	must(t, os.WriteFile(b.Base, []byte("corrupt"), 0400))
	must(t, os.Chmod(b.Base, 0400))
	if b.verifyDisk(ctx) == nil {
		t.Fatal("accepted corrupt backing file")
	}
	must(t, os.Remove(b.Base))
	if b.verifyDisk(ctx) == nil {
		t.Fatal("accepted missing backing file")
	}
	must(t, c.verifyDisk(ctx))
}
