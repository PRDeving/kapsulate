package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"github.com/PRDeving/kapsulate/pkg/delegation"
	"os"
	"os/exec"
	"strings"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/internal/service"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

func hostCommand(e local.State, action string, args []string) error {
	op := local.Operation{Action: "host-" + action}
	if action == "register" {
		return register(e, args)
	}
	if len(args) != 0 {
		return errors.New(usage)
	}
	manager := service.Manager{State: e}
	switch action {
	case "unregister":
		return requestDaemon(e, op)
	case "uninstall":
		if err := manager.Uninstall(); err != nil {
			return err
		}
		fmt.Println("Host service uninstalled. Nodes and disks preserved.")
	case "status":
		mode := manager.Mode()
		if mode == "" {
			mode = "not installed"
		}
		err := e.Ping()
		if err != nil && !daemonStopped(err) {
			return daemonError(e, err)
		}
		active := err == nil
		status := "stopped"
		if active {
			status = "running"
		}
		fmt.Printf("Host · %s · %s\n", status, mode)
		if active {
			return sendRequest(e, op)
		}
	case "start":
		if manager.Mode() == "" {
			return errors.New("run install.sh first")
		}
		if err := manager.Start(); err != nil {
			return err
		}
		fmt.Println("host running")
	case "stop":
		if err := manager.Stop(); err != nil {
			return err
		}
		fmt.Println("host stopped")
	default:
		return errors.New(usage)
	}
	return nil
}

func parseRegister(args []string) (local.Operation, bool, error) {
	op := local.Operation{Action: "host-register"}
	browser := true
	usage := errors.New("usage: kapsulate host register [--accept-agent] [--name NAME] [--no-browser]")
	for len(args) > 0 {
		a := args[0]
		args = args[1:]
		flag, value, set := strings.Cut(a, "=")
		switch {
		case a == "--no-browser" && browser:
			browser = false
		case flag == "--name" && op.Name == "":
			if !set && len(args) > 0 {
				value, args = args[0], args[1:]
			}
			if value == "" || strings.HasPrefix(value, "-") {
				return op, false, usage
			}
			op.Name = value
		default:
			return op, false, usage
		}
	}
	if op.Name == "" {
		op.Name = "host-" + hostspec.NewUUID()[:8]
	}
	return op, browser, op.Validate()
}

func register(e local.State, args []string) error {
	accepted := false
	for i, a := range args {
		if a == "--accept-agent" {
			args = append(args[:i], args[i+1:]...)
			accepted = true
			break
		}
	}
	op, browser, err := parseRegister(args)
	if err != nil {
		return err
	}
	if err := e.Ping(); err != nil {
		return daemonError(e, err)
	}
	fmt.Fprintln(os.Stderr, "Linking installs the proprietary Kapsulate agent. Operators can read history, access services, run tasks, resize and delete ALL existing and future nodes, including nodes with writable shared directories. Tasks may use credentials and incur costs.")
	if !accepted {
		fmt.Fprint(os.Stderr, "Install the agent and grant access? Type yes to continue: ")
		var answer string
		if _, err := fmt.Fscanln(os.Stdin, &answer); err != nil || answer != "yes" {
			return errors.New("registration cancelled")
		}
	}
	return e.RequestWithCode(op, func(raw string) {
		var q delegation.Question
		if json.Unmarshal([]byte(raw), &q) != nil {
			return
		}
		link, code := q.URL, q.Code
		fmt.Printf("Link %s to Kapsulate\n%s\nVerification code: %s\n", op.Name, link, code)
		fmt.Println("Verify the code and approve the request in the dashboard. It expires in 5 minutes.")
		if browser && os.Getenv("SSH_CONNECTION") == "" && os.Getenv("SSH_TTY") == "" {
			// Run in the CLI's desktop session, never in the daemon's environment.
			cmd := exec.Command("xdg-open", link)
			if cmd.Start() == nil {
				go cmd.Wait()
			}
		}
	})
}
