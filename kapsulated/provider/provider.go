// Package provider defines the host's contract with node infrastructure.
package provider

import (
	"context"
	"io"

	"google.golang.org/grpc"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

// Record is persisted by the host. A driver keeps its own state in Node.Dir.
type Record struct {
	Mode      string             `json:"mode"`
	Source    string             `json:"source"`
	Project   string             `json:"project"`
	Provider  string             `json:"provider"`
	UUID      string             `json:"uuid"`
	Name      string             `json:"name,omitempty"`
	Internet  bool               `json:"internet"`
	Resources hostspec.Resources `json:"resources"`
}

type Node struct {
	Record
	Dir string
}

type AuthorizeSSH func(public []byte) (serverKey string, err error)

type Options struct {
	Progress func(string)
	Image    string
}

type Provider interface {
	Name() string
	// Open binds a handle without creating or starting infrastructure.
	Open(Node) Instance
}

// ChannelSource exposes a private transport for the host's per-node gRPC server.
type ChannelSource interface {
	ServeChannel(context.Context, *grpc.Server) error
}

// Hibernator is optional per instance. Hibernate releases compute resources,
// leaving Status stopped. Start must resume the saved session across Open and
// daemon restarts. Stop remains an explicit shutdown. Never fall back to Stop
// on a hibernation error.
type Hibernator interface {
	Hibernate(context.Context) error
}

// HibernatePreparer is an optional guest preparation step. It runs before
// the last idle check so a slow guest operation cannot invalidate the check.
type HibernatePreparer interface {
	Hibernator
	PrepareHibernate(context.Context, AuthorizeSSH) error
}

type Instance interface {
	// Prepare runs once before registration. Start must tolerate retries.
	Prepare(context.Context, Options, io.Writer) error
	Start(context.Context, io.Writer) error
	// Status returns running, stopped or paused.
	Status() (string, error)
	Stop(context.Context) error
	// SetInternet only changes the public uplink. Start applies Record.Internet before boot.
	SetInternet(enabled bool) error
	// Resize is applied offline and must be safe to repeat after an interrupted registry write.
	Resize(context.Context, hostspec.Resources, io.Writer) error
	Logs(context.Context, int, bool, io.Writer) error
	// Destroy releases external resources before the host removes Node.Dir.
	Destroy(context.Context, io.Writer) error
	SSH(context.Context, AuthorizeSSH, io.Reader, io.Writer, io.Writer) error
}
