package qemu

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"

	channel "github.com/PRDeving/kapsulate/pkg/nodegateway"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

func (m *machine) seed(ctx context.Context, out io.Writer) error {
	tmp, err := os.MkdirTemp(m.path(), ".seed-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	cert, token, err := channel.Create(m.path("connection"), m.UUID, guestGateway)
	if err != nil {
		return err
	}
	settings, err := json.Marshal(map[string]string{"node": m.UUID, "endpoint": channelAddress})
	if err != nil {
		return err
	}
	provisioned := []map[string]string{
		{"path": "/etc/kapsulate/project-mode", "owner": "root:root", "permissions": "0644", "content": m.Mode},
		{"path": "/etc/kapsulate/host.crt", "owner": "root:root", "permissions": "0644", "content": string(cert)},
		{"path": "/etc/kapsulate/channel.json", "owner": "root:root", "permissions": "0644", "content": string(settings)},
		{"path": "/etc/kapsulate/enroll.token", "owner": "root:root", "permissions": "0600", "content": token},
	}
	user := map[string]any{"name": "kapsulate", "shell": "/bin/bash", "groups": []string{"docker"}, "lock_passwd": true, "sudo": "ALL=(ALL) NOPASSWD:ALL"}
	if m.Mode == "fs" {
		user["uid"] = guestUID
	}
	config, err := json.Marshal(map[string]any{
		"users": []any{user}, "disable_root": true, "ssh_pwauth": false,
		// An explicit empty key map suppresses cloud-init host key generation.
		"ssh_deletekeys": true, "ssh_keys": map[string]string{},
		"write_files": provisioned,
	})
	if err != nil {
		return err
	}
	data := filepath.Join(tmp, "data")
	if err := os.Mkdir(data, 0700); err != nil {
		return err
	}
	if err := files.WritePrivate(filepath.Join(data, "user-data"), append([]byte("#cloud-config\n"), config...)); err != nil {
		return err
	}
	if err := files.WritePrivate(filepath.Join(data, "network-config"), []byte(networkConfig)); err != nil {
		return err
	}
	if err := files.WriteJSON(filepath.Join(data, "meta-data"), map[string]string{"instance-id": m.UUID, "local-hostname": "kapsulate-" + m.UUID}); err != nil {
		return err
	}
	iso := m.path("seed.iso")
	if err := makeSeed(ctx, out, iso, data); err != nil {
		return err
	}
	return os.Chmod(iso, 0600)
}
