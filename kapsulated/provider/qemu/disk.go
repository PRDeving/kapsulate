package qemu

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func (m machine) createDisk(ctx context.Context, out io.Writer) error {
	disk := m.path("system.qcow2")
	if err := runTool(ctx, out, "qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
		"-b", m.Base, disk, fmt.Sprintf("%dM", m.Resources.StorageMiB)); err != nil {
		return err
	}
	return os.Chmod(disk, 0600)
}

type diskInfo struct {
	Bytes    int64  `json:"virtual-size"`
	Backing  string `json:"backing-filename"`
	Format   string `json:"backing-filename-format"`
	Specific struct {
		Data struct {
			File string `json:"data-file"`
		} `json:"data"`
	} `json:"format-specific"`
}

func inspectDisk(ctx context.Context, path string) (diskInfo, error) {
	var info diskInfo
	data, err := exec.CommandContext(ctx, "qemu-img", "info", "--output=json", "-f", "qcow2", path).Output()
	if err != nil {
		return info, fmt.Errorf("could not read image: %w", err)
	}
	if json.Unmarshal(data, &info) != nil || info.Bytes <= 0 || info.Specific.Data.File != "" {
		return info, errors.New("a QCOW2 disk without an external data file is required")
	}
	return info, nil
}

// Shared projects are writable by the guest. Keep the base out of that tree
// and out of any per-node directory that destroy can remove.
func (m machine) checkBaseLocation() error {
	cache := filepath.Dir(filepath.Dir(m.Base))
	if m.Mode == "fs" && (files.Within(cache, m.Source) || files.Within(m.Source, cache)) {
		return errors.New("the shared directory and the image store must be separate")
	}
	if files.Within(m.Base, filepath.Dir(m.Dir)) {
		return errors.New("base image must be outside the node directory")
	}
	return nil
}

func (m machine) diskSize(ctx context.Context) (int64, error) {
	if !files.Regular(m.path("system.qcow2")) {
		return 0, errors.New("invalid disk")
	}
	if err := m.checkBaseLocation(); err != nil {
		return 0, err
	}
	if !filepath.IsAbs(m.Base) || !files.Directory(filepath.Dir(m.Base)) || filepath.Base(filepath.Dir(m.Base)) != "sha256-"+m.SHA256 {
		return 0, errors.New("invalid base image path")
	}
	if err := verifyBase(m.Base, m.SHA256); err != nil {
		return 0, err
	}
	disk, err := inspectDisk(ctx, m.path("system.qcow2"))
	if err != nil {
		return 0, err
	}
	if disk.Backing != m.Base || disk.Format != "qcow2" {
		return 0, errors.New("disk overlay does not match the base image or registered size")
	}
	return disk.Bytes, nil
}

func (m machine) verifyDisk(ctx context.Context) error {
	size, err := m.diskSize(ctx)
	if err != nil {
		return err
	}
	if size != int64(m.Resources.StorageMiB)<<20 {
		return errors.New("disk size does not match the registry. If a resize was interrupted, repeat it")
	}
	return nil
}

func (m machine) Resize(ctx context.Context, next hostspec.Resources, out io.Writer) error {
	if next.StorageMiB < m.Resources.StorageMiB {
		return errors.New("shrinking the disk is not supported")
	}
	if next.StorageMiB == m.Resources.StorageMiB {
		return nil
	}
	if err := files.ReadJSON(m.path("qemu.json"), &m.metadata); err != nil {
		return err
	}
	size, err := m.diskSize(ctx)
	if err != nil {
		return err
	}
	if size == int64(next.StorageMiB)<<20 {
		return nil
	}
	if size != int64(m.Resources.StorageMiB)<<20 {
		return errors.New("disk size does not match the registry")
	}
	return runTool(ctx, out, "qemu-img", "resize", "-q", "-f", "qcow2", m.path("system.qcow2"), fmt.Sprintf("%dM", next.StorageMiB))
}

func checkDiskSize(ctx context.Context, image string, storageMiB int) error {
	info, err := inspectDisk(ctx, image)
	if err != nil {
		return err
	}
	if info.Backing != "" {
		return errors.New("base image must be self-contained with no backing file")
	}
	if int64(storageMiB)<<20 < info.Bytes {
		return fmt.Errorf("--storage requires at least %d MiB for this image", 1+((info.Bytes-1)>>20))
	}
	return nil
}
