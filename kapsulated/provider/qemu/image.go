package qemu

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	files "github.com/PRDeving/kapsulate/pkg/state"
)

const baseDiskMiB = 12 * 1024

func imagesDir() (string, error) {
	if path := os.Getenv("KAPSULATE_IMAGES"); path != "" {
		return path, nil
	}
	home, err := os.UserHomeDir()
	return filepath.Join(home, ".local/share/kapsulate/images"), err
}

func makeSeed(ctx context.Context, out io.Writer, iso, data string) error {
	tool, err := exec.LookPath("genisoimage")
	if err != nil {
		tool, err = exec.LookPath("mkisofs")
		if err != nil {
			return errors.New("genisoimage or mkisofs is required")
		}
	}
	cmd := exec.CommandContext(ctx, tool, "-quiet", "-o", iso, "-V", "cidata", "-J", "-R", data)
	cmd.Stderr = out
	return cmd.Run()
}

const (
	runtimeVersion = "runtime-v0.5.0"
	runtimeURL     = "https://github.com/PRDeving/kapsulate/releases/download/" + runtimeVersion
	runtimeFile    = "runtime-linux-amd64.qcow2"
	maxImageSize   = 2 << 30
)

func validRuntimeURL(u *url.URL) bool {
	return u.Hostname() != "" && u.User == nil && (u.Scheme == "https" ||
		(u.Scheme == "http" && (u.Hostname() == "127.0.0.1" || u.Hostname() == "::1")))
}

func fetch(ctx context.Context, location string, dst io.Writer, limit int64) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, location, nil)
	if err != nil || !validRuntimeURL(req.URL) {
		return errors.New("runtime downloads require HTTPS or local loopback")
	}
	client := http.Client{Timeout: 30 * time.Minute, CheckRedirect: func(next *http.Request, via []*http.Request) error {
		if len(via) >= 10 || !validRuntimeURL(next.URL) || next.URL.Scheme != via[0].URL.Scheme {
			return errors.New("runtime redirect not allowed")
		}
		return nil
	}}
	res, err := client.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return fmt.Errorf("runtime download: %s", res.Status)
	}
	n, err := io.Copy(dst, io.LimitReader(res.Body, limit+1))
	if err != nil {
		return err
	}
	if n == 0 || n > limit {
		return errors.New("invalid runtime download size")
	}
	return nil
}

func runtimeDigest(manifest string) (string, error) {
	fields := strings.Fields(manifest)
	if len(fields) != 2 || fields[1] != runtimeFile || len(fields[0]) != sha256.Size*2 {
		return "", errors.New("invalid runtime SHA-256 manifest")
	}
	if _, err := hex.DecodeString(fields[0]); err != nil {
		return "", errors.New("invalid runtime SHA-256 checksum")
	}
	return strings.ToLower(fields[0]), nil
}

// Releases and developer images share the same content-addressed store. Only
// release references depend on the mirror. No overlay points to a mutable path.
func pinBase(ctx context.Context, out io.Writer, source string) (string, string, error) {
	return pinBaseWithProgress(ctx, out, source, nil)
}

func pinBaseWithProgress(ctx context.Context, out io.Writer, source string, progress func(string)) (string, string, error) {
	cache, err := imagesDir()
	if err != nil {
		return "", "", err
	}
	cache, err = filepath.Abs(cache)
	if err != nil {
		return "", "", err
	}
	if err = os.MkdirAll(cache, 0700); err != nil {
		return "", "", err
	}
	cache, err = filepath.EvalSymlinks(cache)
	if err != nil {
		return "", "", err
	}
	lock, err := files.LockDir(cache)
	if err != nil {
		return "", "", err
	}
	defer lock.Close()

	var digest, ref, location string
	if source == "" {
		base, key := runtimeURL, runtimeVersion
		if mirror := os.Getenv("KAPSULATE_RUNTIME_URL"); mirror != "" {
			base = strings.TrimRight(mirror, "/")
			key = fmt.Sprintf("%s-%x", runtimeVersion, sha256.Sum256([]byte(base)))
		}
		location = base + "/" + runtimeFile
		ref = filepath.Join(cache, key+".sha256")
		if files.Regular(ref) {
			manifest, err := os.ReadFile(ref)
			if err != nil {
				return "", "", err
			}
			digest, err = runtimeDigest(string(manifest))
			if err != nil {
				return "", "", err
			}
		} else {
			var manifest strings.Builder
			if err := fetch(ctx, location+".sha256", &manifest, 1024); err != nil {
				return "", "", fmt.Errorf("could not download %s. For development use --image PATH: %w", runtimeVersion, err)
			}
			digest, err = runtimeDigest(manifest.String())
			if err != nil {
				return "", "", err
			}
		}
	} else {
		source, err = filepath.EvalSymlinks(source)
		if err != nil {
			return "", "", err
		}
		digest, err = fileDigest(source)
		if err != nil {
			return "", "", err
		}
	}

	dir := filepath.Join(cache, "sha256-"+digest)
	path := filepath.Join(dir, runtimeFile)
	if files.Directory(dir) {
		if err := verifyBase(path, digest); err != nil {
			return "", "", err
		}
	} else {
		if source == "" {
			if progress != nil {
				progress("downloading")
			}
			fmt.Fprintln(out, "Downloading", runtimeVersion, "for QEMU/KVM…")
		}
		if err := publishBase(ctx, dir, source, location, digest); err != nil {
			return "", "", err
		}
	}
	if ref != "" && !files.Regular(ref) {
		if err := files.WritePrivate(ref, []byte(digest+"  "+runtimeFile+"\n")); err != nil {
			return "", "", err
		}
	}
	return path, digest, nil
}

func publishBase(ctx context.Context, dir, source, location, digest string) error {
	tmp, err := os.MkdirTemp(filepath.Dir(dir), ".pull-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	disk, err := os.OpenFile(filepath.Join(tmp, runtimeFile), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0400)
	if err != nil {
		return err
	}
	hash := sha256.New()
	dst := io.MultiWriter(disk, hash)
	if source == "" {
		err = fetch(ctx, location, dst, maxImageSize)
	} else {
		var src *os.File
		if src, err = os.Open(source); err == nil {
			_, err = io.Copy(dst, src)
			src.Close()
		}
	}
	if err = errors.Join(err, disk.Close()); err != nil {
		return err
	}
	if hex.EncodeToString(hash.Sum(nil)) != digest {
		return errors.New("image SHA-256 mismatch")
	}
	return os.Rename(tmp, dir)
}

func fileDigest(path string) (string, error) {
	if !files.Regular(path) {
		return "", fmt.Errorf("missing or invalid image: %s", path)
	}
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	hash := sha256.New()
	if _, err = io.Copy(hash, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(hash.Sum(nil)), nil
}

func verifyBase(path, digest string) error {
	info, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("missing base image: %w", err)
	}
	if info.Mode().Perm()&0222 != 0 {
		return errors.New("base image must be read-only")
	}
	actual, err := fileDigest(path)
	if err != nil {
		return err
	}
	if actual != digest {
		return errors.New("base image SHA-256 mismatch")
	}
	return nil
}
