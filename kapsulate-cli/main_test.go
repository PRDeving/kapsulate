package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

const testUUID = "c361d36a-66f7-453d-8204-a45ff981938d"

func TestNodeCommands(t *testing.T) {
	cwd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		action string
		args   []string
		want   local.Operation
	}{
		{"list", nil, local.Operation{Action: "list"}},
		{"list", []string{"--json"}, local.Operation{Action: "list", JSON: true}},
		{"status", []string{"--json", "."}, local.Operation{Action: "status", Target: cwd, JSON: true}},
		{"logs", []string{testUUID, "--tail=12", "--follow"}, local.Operation{Action: "logs", Target: testUUID, Tail: 12, Follow: true}},
		{"logs", []string{"-f", "-n", "1", "."}, local.Operation{Action: "logs", Target: cwd, Tail: 1, Follow: true}},
		{"restart", []string{testUUID}, local.Operation{Action: "restart", Target: testUUID}},
		{"resize", []string{"--ram=3072MiB", ".", "--cpu", "4", "--storage=40G", "--restart"}, local.Operation{Action: "resize", Target: cwd, Resources: hostspec.Resources{CPU: 4, RAMMiB: 3072, StorageMiB: 40960}, Restart: true}},
		{"create", nil, local.Operation{Action: "create"}},
		{"create", []string{"--name", "Design 1"}, local.Operation{Action: "create", Name: "Design 1"}},
		{"create", []string{"--fs", ".", "--name=api-dev"}, local.Operation{Action: "create", FS: cwd, Name: "api-dev"}},
		{"create", []string{"--internet", "on"}, local.Operation{Action: "create", Internet: "on"}},
		{"create", []string{"--fs=.", "--internet=off"}, local.Operation{Action: "create", FS: cwd, Internet: "off"}},
		{"forward", []string{".", "3000", "8080:8000"}, local.Operation{Action: "forward", Target: cwd, Ports: "3000 8080:8000"}},
		{"services", []string{testUUID, "--json"}, local.Operation{Action: "services", Target: testUUID, JSON: true}},
		{"ports", []string{testUUID, "--json"}, local.Operation{Action: "ports", Target: testUUID, JSON: true}},
		{"unforward", []string{".", "8080"}, local.Operation{Action: "unforward", Target: cwd, Ports: "8080"}},
		{"internet", []string{"."}, local.Operation{Action: "internet", Target: cwd}},
		{"internet", []string{testUUID, "off"}, local.Operation{Action: "internet", Target: testUUID, Internet: "off"}},
		{"internet", []string{".", "on"}, local.Operation{Action: "internet", Target: cwd, Internet: "on"}},
		{"create", []string{"--fs", "."}, local.Operation{Action: "create", FS: cwd}},
		{"create", []string{"--image", "vm.qcow2", "--fs=" + testUUID}, local.Operation{Action: "create", FS: filepath.Join(cwd, testUUID), Image: filepath.Join(cwd, "vm.qcow2")}},
		{"destroy", []string{"/tmp/a b"}, local.Operation{Action: "destroy", Target: "/tmp/a b"}},
		{"destroy", []string{testUUID}, local.Operation{Action: "destroy", Target: testUUID}},
		{"ssh", []string{"./" + testUUID}, local.Operation{Action: "ssh", Target: filepath.Join(cwd, testUUID)}},
		{"ssh", []string{strings.ToUpper(testUUID)}, local.Operation{Action: "ssh", Target: testUUID}},
		{"start", []string{"."}, local.Operation{Action: "start", Target: cwd}},
		{"stop", []string{testUUID}, local.Operation{Action: "stop", Target: testUUID}},
		{"send", []string{testUUID, "hello there"}, local.Operation{Action: "send", Target: testUUID, Message: "hello there"}},
		{"send", []string{".", "--", "--hello 'x' $HOME"}, local.Operation{Action: "send", Target: cwd, Message: "--hello 'x' $HOME"}},
	} {
		t.Run(test.action, func(t *testing.T) {
			op, err := parseNode(test.action, test.args)
			if err != nil || op != test.want {
				t.Fatalf("got %+v, err=%v", op, err)
			}
		})
	}
}

func TestRejectInvalidCommandsBeforeDispatch(t *testing.T) {
	for _, args := range [][]string{
		{"services"}, {"services", ".", "80"}, {"ports"}, {"ports", ".", "80"}, {"forward", "."}, {"forward", ".", "0"}, {"forward", ".", "65536"},
		{"forward", ".", "8080:22"}, {"forward", ".", "80:0"}, {"forward", ".", ":80"}, {"forward", ".", "80:"},
		{"forward", ".", "127.0.0.1:8080:80"}, {"forward", ".", "80", "80:81"}, {"forward", ".", "80", "--json"},
		{"unforward", ".", "80:80"}, {"unforward", ".", "80", "81"}, {"unforward", "."},
		{"internet"}, {"internet", ".", ""}, {"internet", ".", "true"}, {"internet", ".", "on", "off"}, {"internet", ".", "--json"},
		{"create", "--internet"}, {"create", "--internet=restricted"}, {"create", "--internet", "off", "--internet=on"}, {"start", ".", "--internet=off"},
		{"list", "."}, {"list", "--follow"}, {"status"}, {"status", "--tail", "4", "."}, {"logs", "--tail=0", "."}, {"logs", "-n", "-1", "."}, {"logs", ".", "-n", "2", "--tail=1"}, {"restart", "--restart", "."},
		{"resize"}, {"resize", "."}, {"resize", ".", "--restart"}, {"resize", ".", "--cpu", "0"}, {"resize", ".", "--fs", "."}, {"create", "--no-profiles"}, {"resize", ".", "--ram", "3G", "--ram=2G"},
		{"create", "."}, {"create", "--fs"}, {"create", "--git=https://example.org/repo.git"},
		{"create", "--git", "https://example.org/test"},
		{"create", "--fs=.", "--fs=."},
		{"create", "--name"}, {"create", "--name="}, {"create", "--name", "a", "--name=b"},
		{"create", "--name", "a/b"}, {"start", ".", "--name=demo"},
		{"start", "--fs", "."}, {"ssh"}, {"destroy"}, {"destroy", "--all"}, {"destroy", ""}, {"stop", ".", "other"},
		{"send"}, {"send", "."}, {"send", ".", "   "}, {"ssh", ".", "--host=local"}, {"create", "--host", "ssh://me@test", "."}, {"exec", "."}, {"host-unregister", "."},
	} {
		if _, err := parseNode(args[0], args[1:]); err == nil {
			t.Errorf("accepted %q", args)
		}
	}
	for _, op := range []local.Operation{{Action: "start", Target: testUUID, Internet: "on"}, {Action: "internet", Target: testUUID, Internet: "yes"}, {Action: "delete", Target: "/tmp"}, {Action: "destroy", Target: "--all"}, {Action: "create", Target: testUUID}} {
		if err := op.Validate(); err == nil {
			t.Errorf("accepted invalid provider command: %v", op)
		}
	}
}

func TestCreateResources(t *testing.T) {
	for _, test := range []struct {
		args []string
		want hostspec.Resources
	}{
		{nil, hostspec.Resources{CPU: 2, RAMMiB: 4096, StorageMiB: 32768}},
		{[]string{"--cpu=3", "--fs", ".", "--ram", "3072MiB", "--storage=24G"}, hostspec.Resources{CPU: 3, RAMMiB: 3072, StorageMiB: 24576}},
		{[]string{"--storage", "64", "--ram=8"}, hostspec.Resources{CPU: 2, RAMMiB: 8192, StorageMiB: 65536}},
		{[]string{"--storage", "1tib", "--image", "base"}, hostspec.Resources{CPU: 2, RAMMiB: 4096, StorageMiB: 1048576}},
	} {
		op, err := parseNode("create", test.args)
		if err != nil || op.Resources.WithDefaults(hostspec.DefaultResources()) != test.want {
			t.Errorf("%v: got %+v, %v", test.args, op.Resources, err)
		}
	}
	for _, args := range [][]string{
		{"--cpu"}, {"--cpu=0"}, {"--cpu=4097"}, {"--cpu=4G"}, {"--cpu", "2", "--cpu=3"},
		{"--ram", "-1"}, {"--ram=0G"}, {"--ram=3.5"}, {"--ram=5x"}, {"--ram=9223372036854775807T"},
		{"--storage="}, {"--storage=0"}, {"--storage", "--cpu"}, {"--hd=24"},
	} {
		if _, err := parseNode("create", args); err == nil {
			t.Errorf("accepted %v", args)
		}
	}
	if _, err := parseNode("start", []string{".", "--cpu=3"}); err == nil {
		t.Fatal("allowed resource changes on start")
	}
}

func TestNoPerNodeSharing(t *testing.T) {
	for action, args := range map[string][]string{"share": {".", "--name", "demo"}, "unshare": {testUUID}} {
		err := hostCommand(local.State{}, action, args)
		if err == nil || err.Error() != usage || strings.Contains(usage, action+" ") {
			t.Errorf("expected unknown host command %s, got %v", action, err)
		}
	}
}

func TestPowerPolicy(t *testing.T) {
	for _, args := range [][]string{{".", "auto", "--idle", "0s"}, {".", "auto", "--idle", "-1m"}, {".", "auto", "--idle", "10"}, {".", "manual", "--idle", "5m"}, {".", "other"}} {
		if _, err := parseNode("power", args); err == nil {
			t.Fatal(args)
		}
	}
	op, err := parseNode("power", []string{".", "auto", "--idle", "2m"})
	if err != nil || op.Policy != "auto" || op.IdleTimeout != "2m" {
		t.Fatal(op, err)
	}
}

func TestNodeSendStdin(t *testing.T) {
	original := os.Stdin
	defer func() { os.Stdin = original }()
	message := strings.Repeat("Ω\n", hostspec.MaxMessageBytes/3)
	for _, suffix := range []string{"", " "} {
		path := filepath.Join(t.TempDir(), "message")
		if err := os.WriteFile(path, []byte(message+suffix), 0600); err != nil {
			t.Fatal(err)
		}
		input, err := os.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		os.Stdin = input
		op, err := parseNode("send", []string{testUUID, "--stdin"})
		input.Close()
		if suffix == "" && (err != nil || op.Message != message) {
			t.Fatalf("read %d bytes: %v", len(op.Message), err)
		}
		if suffix != "" && err == nil {
			t.Fatal("accepted oversized message")
		}
	}
}

func TestRegisterOptions(t *testing.T) {
	op, browser, err := parseRegister(nil)
	if err != nil || !browser || op.Target != "" || !strings.HasPrefix(op.Name, "host-") {
		t.Fatal(op, browser, err)
	}
	op, browser, err = parseRegister([]string{"--name", "pc", "--no-browser"})
	if err != nil || browser || op.Target != "" || op.Name != "pc" {
		t.Fatal(op, browser, err)
	}
	for _, args := range [][]string{
		{"--name"}, {"--name="}, {"--name", ""}, {"--name", "a/b"}, {"--name=a", "--name", "b"},
		{"https://other.example"}, {"a", "b"}, {"--token", "secret"}, {"--no-browser", "--no-browser"},
	} {
		if _, _, err := parseRegister(args); err == nil {
			t.Fatal("accepted", args)
		}
	}
}
