// Package local defines the per-user state and the CLI/daemon socket protocol.
package local

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

const MaxPacket = 128 * 1024

func (e State) Socket() string { return filepath.Join(e.Dir, "host.sock") }

type Operation struct {
	Action       string
	Policy       string
	IdleTimeout  string
	WakeOnDemand string
	Target       string
	Message      string
	MessageBytes int `json:",omitempty"` // Number of raw UTF-8 bytes following the control packet.
	Ports        string
	Internet     string // Empty means unspecified on create, or query on internet.
	FS           string
	Image        string
	Name         string
	Resources    hostspec.Resources
	JSON         bool
	Tail         int
	Follow       bool
	Restart      bool
}

// Bare UUIDs refer to the host's local registry. ./<uuid> is always a path.
// Validate the typed request on both sides of the socket.
func (op Operation) Validate() error {
	if op.Name != "" {
		if op.Action != "create" && op.Action != "host-register" {
			return errors.New("--name is only available with node create and host register")
		}
		if !hostspec.ValidName(op.Name) {
			return errors.New("--name accepts up to 63 letters, digits, spaces, periods, hyphens and underscores. Start with a letter, digit or underscore")
		}
	}
	if op.Policy != "" || op.IdleTimeout != "" || op.WakeOnDemand != "" {
		if op.Policy != "auto" && (op.IdleTimeout != "" || op.WakeOnDemand != "") {
			return errors.New("--idle and --wake-on-demand require auto")
		}
		if op.WakeOnDemand != "" && op.WakeOnDemand != "on" && op.WakeOnDemand != "off" {
			return errors.New("--wake-on-demand accepts on or off")
		}
		if op.Action != "power" {
			return errors.New("power policy requires node power")
		}
		if err := ValidatePower(op.Policy, op.IdleTimeout); err != nil {
			return err
		}
	}
	if op.Action == "forward" || op.Action == "unforward" {
		if _, err := op.PortMappings(); err != nil {
			return err
		}
	} else if op.Ports != "" {
		return errors.New("unexpected ports")
	}
	if op.Internet != "" {
		if op.Action != "create" && op.Action != "internet" {
			return errors.New("Only node create and node internet can configure internet access")
		}
		if op.Internet != "on" && op.Internet != "off" {
			return errors.New("Internet accepts on or off")
		}
	}
	if op.Action != "create" && (op.FS != "" || op.Image != "") {
		return errors.New("source and image can only be set when creating a node")
	}
	if op.Action == "create" || op.Action == "resize" {
		if err := op.Resources.Validate(); err != nil {
			return err
		}
	} else if op.Resources != (hostspec.Resources{}) {
		return errors.New("resource options require create or resize")
	}
	if op.Restart && op.Action != "resize" || op.JSON && op.Action != "list" && op.Action != "status" && op.Action != "ports" && op.Action != "services" ||
		(op.Tail != 0 || op.Follow) && op.Action != "logs" {
		return errors.New("invalid options for this operation")
	}
	if op.Tail < 0 {
		return errors.New("--tail requires a positive integer")
	}
	if op.Action == "resize" && op.Resources == (hostspec.Resources{}) {
		return errors.New("specify at least one of --cpu, --ram or --storage")
	}
	switch op.Action {
	case "host-status", "host-unregister":
		return nil
	case "host-register":
		if op.Target != "" || op.Name == "" {
			return errors.New("expected a host name without a URL")
		}
		return nil
	case "list":
		if op.Target != "" {
			return errors.New("node list does not accept a path or UUID")
		}
	case "create":
		if op.Target != "" {
			return errors.New("node create only accepts paths with --fs")
		}
		if (op.FS != "" && !filepath.IsAbs(op.FS)) || (op.Image != "" && !filepath.IsAbs(op.Image)) {
			return errors.New("an absolute path is required")
		}
	case "power", "destroy", "start", "stop", "ssh", "send", "status", "logs", "restart", "resize", "internet", "ports", "services", "forward", "unforward":
		if !filepath.IsAbs(op.Target) && !hostspec.IsUUID(op.Target) {
			return errors.New("an absolute path or a node UUID is required")
		}
		if op.Action == "send" && !hostspec.ValidMessage(op.Message) {
			return errors.New("enter a UTF-8 request of up to 3 MiB")
		}
	default:
		return errors.New("invalid operation")
	}
	if strings.ContainsAny(op.Target+op.FS+op.Image, "\x00\n\r") {
		return errors.New("invalid path")
	}
	return nil
}

type State struct{ Root, Dir string }

func Open() (State, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return State{}, err
	}
	root := os.Getenv("KAPSULATE_HOME")
	if root == "" {
		root = filepath.Join(home, ".kapsulate")
	}
	root, err = filepath.Abs(root)
	if err != nil {
		return State{}, err
	}
	if strings.ContainsAny(root, "\r\n") {
		return State{}, errors.New("KAPSULATE_HOME cannot contain line breaks")
	}
	if images := os.Getenv("KAPSULATE_IMAGES"); images != "" {
		path, err := filepath.Abs(images)
		if err != nil {
			return State{}, err
		}
		if err = os.Setenv("KAPSULATE_IMAGES", path); err != nil {
			return State{}, err
		}
	}
	e := State{root, filepath.Join(root, ".services")}
	if err = os.MkdirAll(e.Dir, 0700); err != nil {
		return e, err
	}
	info, err := os.Lstat(e.Dir)
	if err != nil {
		return e, err
	}
	if !info.IsDir() || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return e, errors.New("a private .services directory (0700) is required")
	}
	return e, os.Setenv("KAPSULATE_HOME", root)
}

func ValidatePower(policy, timeout string) error {
	switch policy {
	case "auto", "always-on", "manual":
	default:
		return errors.New("invalid policy: expected auto, always-on or manual")
	}
	if timeout != "" {
		d, err := time.ParseDuration(timeout)
		if err != nil || d < time.Second {
			return errors.New("--idle requires a duration of at least 1s, such as 10m")
		}
	}
	return nil
}
