package main

import (
	"errors"
	"io"
	"os"
	"syscall"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/internal/service"
)

func daemonStopped(err error) bool {
	return errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ECONNREFUSED)
}

func daemonError(e local.State, err error) error {
	switch {
	case daemonStopped(err):
		manager := service.Manager{State: e}
		if manager.Mode() == "" {
			return errors.New("The kapsulated service is not installed. Run install.sh")
		}
		return errors.New("The kapsulated service is stopped. Run kapsulate host start")
	case errors.Is(err, os.ErrPermission):
		return errors.New("No permission to connect to kapsulated. Check your user account and KAPSULATE_HOME permissions")
	default:
		return errors.New("kapsulated is not responding. Check the service and its logs")
	}
}

func requestDaemon(e local.State, op local.Operation) error {
	if err := e.Ping(); err != nil {
		return daemonError(e, err)
	}
	return sendRequest(e, op)
}

// The daemon can stop between the ping and the operation. Never retry a
// request that may already have reached the node.
func sendRequest(e local.State, op local.Operation) error {
	err := e.Request(op)
	switch {
	case daemonStopped(err), errors.Is(err, os.ErrPermission):
		return daemonError(e, err)
	case errors.Is(err, io.EOF), errors.Is(err, syscall.ECONNRESET), errors.Is(err, syscall.EPIPE):
		return errors.New("Lost connection to kapsulated. Run kapsulate host status and check the operation result")
	default:
		return err
	}
}
