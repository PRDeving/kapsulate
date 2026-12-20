package local

import (
	"strings"
	"testing"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

func TestOperationNames(t *testing.T) {
	for _, op := range []Operation{{Action: "create"}, {Action: "host-register"}} {
		op.Name = strings.Repeat("Ω", 63)
		if err := op.Validate(); err != nil {
			t.Fatal(err)
		}
		for _, name := range []string{" ", "-demo", "a\nb", "a/b", strings.Repeat("Ω", 64)} {
			op.Name = name
			if op.Validate() == nil {
				t.Errorf("%s accepted %q", op.Action, name)
			}
		}
	}
}

func TestRejectPerNodeSharing(t *testing.T) {
	for _, action := range []string{"host-share", "host-unshare"} {
		op := Operation{Action: action, Target: "320f82fc-4ed1-4a46-9644-1830e4b58789", Name: "demo"}
		if op.Validate() == nil {
			t.Errorf("allowed %s", action)
		}
	}
}

func TestRejectServerOperations(t *testing.T) {
	for _, action := range []string{"system", "serve", "host-run", "invite", "revoke"} {
		if err := (Operation{Action: action, Target: "/demo"}).Validate(); err == nil {
			t.Errorf("allowed %q", action)
		}
	}
}

func TestRejectInvalidResourceRequests(t *testing.T) {
	for _, r := range []hostspec.Resources{{CPU: -1}, {RAMMiB: -2}, {StorageMiB: 1 << 43}} {
		if err := (Operation{Action: "create", FS: "/demo", Resources: r}).Validate(); err == nil {
			t.Errorf("accepted invalid resource request %+v", r)
		}
	}
	if err := (Operation{Action: "start", Target: "/demo", Resources: hostspec.Resources{CPU: 3}}).Validate(); err == nil {
		t.Fatal("accepted resources on start")
	}
}

func TestNodeOptionsCannotBeReusedOnOtherActions(t *testing.T) {
	for _, op := range []Operation{
		{Action: "start", Target: "/p", Name: "demo"},
		{Action: "list", Target: "/p"}, {Action: "status", Target: "/p", Follow: true}, {Action: "logs", Target: "/p", Tail: -1},
		{Action: "resize", Target: "/p"}, {Action: "resize", Target: "/p", Resources: hostspec.Resources{CPU: -3}},
		{Action: "resize", Target: "/p", Resources: hostspec.Resources{CPU: 4}, Image: "/image"},
		{Action: "start", Target: "/p", Restart: true}, {Action: "restart", Target: "/p", JSON: true},
	} {
		if op.Validate() == nil {
			t.Errorf("accepted %+v", op)
		}
	}
}
