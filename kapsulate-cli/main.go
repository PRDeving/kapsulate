// Kapsulate is a per-user Linux CLI. Only the host owns local VM operations.
package main

import (
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/internal/skills"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

const usage = `kapsulate host start | stop | status | uninstall
kapsulate host register [--accept-agent] [--name NAME] [--no-browser]
kapsulate host unregister
kapsulate skills install [both|agents|claude]
kapsulate node create [--name NAME] [--fs PATH] [--internet on|off] [--cpu N] [--ram SIZE] [--storage SIZE] [--image QCOW2]
kapsulate node destroy PATH|UUID
kapsulate node ssh PATH|UUID
kapsulate node internet PATH|UUID [on|off]
kapsulate node power PATH|UUID [auto [--idle 10m] [--wake-on-demand on|off]|always-on|manual]
kapsulate node forward PATH|UUID [LOCAL:]PORT ...
kapsulate node services PATH|UUID [--json]
kapsulate node ports PATH|UUID [--json]
kapsulate node unforward PATH|UUID LOCAL
kapsulate node send PATH|UUID MESSAGE|--stdin
kapsulate node list [--json]
kapsulate node status PATH|UUID [--json]
kapsulate node logs PATH|UUID [--tail N] [--follow]
kapsulate node start|stop|restart PATH|UUID
kapsulate node resize PATH|UUID [--cpu N] [--ram SIZE] [--storage SIZE] [--restart]

By default /project is empty. --fs mounts a host directory with read and write access.
Defaults: 2 vCPUs, 4 GiB RAM, 32 GiB disk and internet access enabled.
Sizes default to GiB. You can also use --ram 3072MiB --storage 64G.
Node commands use the local host. Use . for the current directory.
Kapsulate Cloud is optional. Linking a host shares telemetry and TCP service
details for all its nodes and grants full node management, including task execution and deletion.
Stop the node before resizing or use --restart. Disks can only grow.
Destroying a node removes its disk and preserves the original directory.`

func main() {
	if err := run(os.Args[1:]); err != nil {
		if exit, ok := err.(*exec.ExitError); ok && exit.ExitCode() > 0 {
			os.Exit(exit.ExitCode())
		}
		fmt.Fprintln(os.Stderr, "Kapsulate:", err)
		os.Exit(1)
	}
}

func run(args []string) error {
	if len(args) == 0 || args[0] == "help" || args[0] == "--help" || args[0] == "-h" {
		fmt.Println(usage)
		return nil
	}
	if len(args) < 2 {
		return errors.New(usage)
	}
	group, action, rest := args[0], args[1], args[2:]
	if group != "host" && group != "node" && group != "skills" {
		return errors.New(usage)
	}
	if action == "--help" || action == "-h" || (len(rest) == 1 && (rest[0] == "--help" || rest[0] == "-h")) {
		fmt.Println(usage)
		return nil
	}
	if group == "skills" {
		if action != "install" || len(rest) > 1 {
			return errors.New("usage: kapsulate skills install [both|agents|claude]")
		}
		target := "both"
		if len(rest) == 1 {
			target = rest[0]
		}
		return skills.Install(target)
	}
	if group == "node" {
		op, err := parseNode(action, rest)
		if err != nil {
			return err
		}
		env, err := local.Open()
		if err != nil {
			return err
		}
		return requestDaemon(env, op)
	}
	env, err := local.Open()
	if err != nil {
		return err
	}
	return hostCommand(env, action, rest)
}

func parseNode(action string, args []string) (local.Operation, error) {
	op := local.Operation{Action: action}
	switch action {
	case "power", "create", "destroy", "ssh", "send", "start", "stop", "list", "status", "logs", "restart", "resize", "internet", "ports", "services", "forward", "unforward":
	default:
		return op, errors.New(usage)
	}
	var pos []string
	var fromStdin bool
	for len(args) > 0 {
		a := args[0]
		args = args[1:]
		if a == "--" {
			pos = append(pos, args...)
			break
		}
		flag, value, set := strings.Cut(a, "=")
		switch {
		case (action == "list" || action == "status" || action == "ports" || action == "services") && a == "--json":
			op.JSON = true
		case action == "send" && a == "--stdin" && !fromStdin:
			fromStdin = true
		case action == "logs" && (a == "--follow" || a == "-f"):
			op.Follow = true
		case action == "resize" && a == "--restart":
			op.Restart = true
		case action == "power" && (flag == "--idle" || flag == "--wake-on-demand"), action == "logs" && (flag == "--tail" || flag == "-n"),
			action == "create" && (flag == "--name" || flag == "--image" || flag == "--fs" || flag == "--internet"),
			(action == "create" || action == "resize") && (flag == "--cpu" || flag == "--ram" || flag == "--storage"):
			if !set && len(args) > 0 {
				value, args = args[0], args[1:]
			}
			if value == "" || strings.HasPrefix(value, "-") {
				return op, fmt.Errorf("missing valid value for %s", flag)
			}
			switch flag {
			case "--name":
				if op.Name != "" {
					return op, errors.New("specify --name only once")
				}
				op.Name = value
			case "--wake-on-demand":
				if op.WakeOnDemand != "" {
					return op, errors.New("specify --wake-on-demand only once")
				}
				op.WakeOnDemand = value
			case "--idle":
				if op.IdleTimeout != "" {
					return op, errors.New("specify --idle only once")
				}
				op.IdleTimeout = value
			case "--tail", "-n":
				n, err := strconv.Atoi(value)
				if err != nil || n <= 0 || op.Tail != 0 {
					return op, errors.New("--tail requires a single positive integer")
				}
				op.Tail = n
			case "--internet":
				if op.Internet != "" {
					return op, errors.New("specify --internet only once")
				}
				op.Internet = value
			case "--fs":
				if op.FS != "" {
					return op, errors.New("specify --fs only once")
				}
				path, err := filepath.Abs(value)
				if err != nil {
					return op, err
				}
				op.FS = path
			case "--image":
				path, err := filepath.Abs(value)
				if err != nil {
					return op, err
				}
				op.Image = path
			default:
				if err := setResource(&op.Resources, flag, value); err != nil {
					return op, err
				}
			}
		case strings.HasPrefix(a, "-"):
			return op, fmt.Errorf("unknown option %s", a)
		default:
			pos = append(pos, a)
		}
	}
	if action == "list" {
		if len(pos) != 0 {
			return op, errors.New("usage: kapsulate node list [--json]")
		}
		return op, op.Validate()
	}
	if action == "create" {
		if len(pos) != 0 {
			return op, errors.New("use node create without a path or --fs PATH to share a directory")
		}
		return op, op.Validate()
	}
	if action == "forward" || action == "unforward" {
		if len(pos) < 2 {
			return op, fmt.Errorf("specify a node and port for node %s", action)
		}
		op.Ports = strings.Join(pos[1:], " ")
		pos = pos[:1]
	}
	if action == "power" {
		if len(pos) == 2 && pos[1] != "" {
			op.Policy = pos[1]
			pos = pos[:1]
		}
	}
	if action == "internet" {
		if len(pos) < 1 || len(pos) > 2 || (len(pos) == 2 && pos[1] == "") {
			return op, errors.New("usage: kapsulate node internet PATH|UUID [on|off]")
		}
		if len(pos) == 2 {
			op.Internet = pos[1]
			pos = pos[:1]
		}
	}
	if action == "send" {
		if fromStdin && len(pos) == 1 {
			body, err := io.ReadAll(io.LimitReader(os.Stdin, hostspec.MaxMessageBytes+1))
			if err != nil {
				return op, err
			}
			op.Message = string(body)
		} else if !fromStdin && len(pos) == 2 {
			op.Message = pos[1]
		} else {
			return op, errors.New("usage: kapsulate node send PATH|UUID MESSAGE|--stdin")
		}
		pos = pos[:1]
	}
	if len(pos) != 1 || pos[0] == "" {
		return op, errors.New(usage)
	}
	if hostspec.IsUUID(pos[0]) {
		op.Target = strings.ToLower(pos[0])
	} else {
		var err error
		op.Target, err = filepath.Abs(pos[0])
		if err != nil {
			return op, err
		}
	}
	return op, op.Validate()
}

func setResource(r *hostspec.Resources, flag, value string) error {
	var field *int
	switch flag {
	case "--cpu":
		field = &r.CPU
	case "--ram":
		field = &r.RAMMiB
	case "--storage":
		field = &r.StorageMiB
	default:
		return fmt.Errorf("unknown option %s", flag)
	}
	if *field != 0 {
		return fmt.Errorf("repeated option %s", flag)
	}
	suffix := strings.TrimLeft(value, "0123456789")
	number, err := strconv.Atoi(strings.TrimSuffix(value, suffix))
	if err != nil || number == 0 {
		return fmt.Errorf("%s requires a positive integer", flag)
	}
	factor := 1
	if flag == "--cpu" {
		if suffix != "" {
			return errors.New("--cpu requires a whole number of vCPUs")
		}
	} else {
		switch strings.ToUpper(suffix) {
		case "M", "MB", "MIB":
		case "", "G", "GB", "GIB":
			factor = 1024
		case "T", "TB", "TIB":
			factor = 1024 * 1024
		default:
			return fmt.Errorf("%s accepts whole numbers of MiB, GiB or TiB", flag)
		}
	}
	if number > math.MaxInt/factor {
		return fmt.Errorf("%s out of range", flag)
	}
	*field = number * factor
	return nil
}
