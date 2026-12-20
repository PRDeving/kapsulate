// Package delegation describes the local, per-link Unix socket.
// It deliberately excludes filesystem paths, images, SSH and daemon administration.
package delegation

import "github.com/PRDeving/kapsulate/pkg/hostspec"

type Link struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}
type Question struct{ URL, Code string }
type Request struct {
	Method       string
	Command      Command
	Node, Stream string
	After        uint64
}
type Response struct {
	Error   string
	Nodes   []Node
	Entries []Entry
	NodeID  string
}
type Entry struct {
	Seq   uint64
	Event []byte
}
type Command struct {
	ID, Request, Action, Message string
	Port                         int
	LocalPort                    *int
	Create                       *CreateSpec
	Resources                    hostspec.Resources
	Restart                      bool
	Policy, Idle, Wake           string
}
type CreateSpec struct {
	Name, RetryNode string
	Resources       hostspec.Resources
	Internet        bool
}
type Usage struct {
	AgeSeconds *int64    `json:"age_seconds,omitempty"`
	Services   *Services `json:"services,omitempty"`
}
type Node struct {
	Provisioning     string             `json:"provisioning,omitempty"`
	CreationError    string             `json:"creation_error,omitempty"`
	Metrics          []byte             `json:"metrics,omitempty"`
	SleepingServices *Services          `json:"sleeping_services,omitempty"`
	WakeDisabled     bool               `json:"wake_disabled,omitempty"`
	ID               string             `json:"id"`
	Name             string             `json:"name"`
	State            string             `json:"state"`
	Resources        hostspec.Resources `json:"resources"`
	Usage            *Usage             `json:"usage,omitempty"`
}
type Services struct {
	Entries   []Service `json:"entries"`
	Truncated bool      `json:"truncated,omitempty"`
}

type Service struct {
	StreamID      string `json:"stream_id,omitempty"`
	Port          int    `json:"port"`
	Name          string `json:"name"`
	Source        string `json:"source"`
	ContainerPort int    `json:"container_port,omitempty"`
	Project       string `json:"project,omitempty"`
	Health        string `json:"health,omitempty"`
	Loopback      bool   `json:"loopback"`
	Forwarded     []int  `json:"forwarded,omitempty"`
}
