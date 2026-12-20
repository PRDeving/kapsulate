package main

import (
	"fmt"
	"os"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/internal/service"
	"github.com/PRDeving/kapsulate/kapsulated/provider/qemu"
)

func main() {
	if len(os.Args) == 3 && os.Args[1] == "grpc" {
		if qemu.ForwardChannel(os.Args[2]) != nil {
			os.Exit(1)
		}
		return
	}
	if len(os.Args) >= 2 && os.Args[1] == "install" {
		state, err := local.Open()
		e := service.Manager{State: state}
		if err == nil {
			err = e.Install(os.Args[2:])
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, "kapsulated:", err)
			os.Exit(1)
		}
		fmt.Printf("Host installed and running (%s)\n", e.Mode())
		return
	}
	if len(os.Args) != 1 {
		fmt.Fprintln(os.Stderr, "Usage: kapsulated")
		os.Exit(2)
	}
	if err := Serve(); err != nil {
		fmt.Fprintln(os.Stderr, "kapsulated:", err)
		os.Exit(1)
	}
}
