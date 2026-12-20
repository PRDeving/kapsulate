package qemu

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"strings"
	"syscall"
	"testing"

	"github.com/PRDeving/kapsulate/internal/local"
	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestQMPRefusesAnotherVMBeforeShutdown(t *testing.T) {
	id := "expected"
	for _, match := range []bool{false, true} {
		actual := "wrong"
		if match {
			actual = id
		}
		stream := strings.NewReader(fmt.Sprintf(`{"QMP":{}}{"event":"RESET"}{"return":{}}{"return":{"UUID":"%s"}}{"return":{}}`, actual))
		var sent bytes.Buffer
		_, err := qmpCommand(struct {
			io.Reader
			io.Writer
		}{stream, &sent}, id, "system_powerdown")
		if (err == nil) != match || strings.Contains(sent.String(), "system_powerdown") != match {
			t.Errorf("commands %s, error %v", sent.String(), err)
		}
	}
}

func TestUniqueSSHIdentityPerSession(t *testing.T) {
	first, err := sessionKey(context.Background(), t.TempDir())
	must(t, err)
	second, err := sessionKey(context.Background(), t.TempDir())
	must(t, err)
	if len(first) != 32 || bytes.Equal(first, second) {
		t.Fatal("SSH sessions must use distinct Ed25519 keys")
	}
	if err := (local.Operation{Action: "send", Target: "e84c0d80-fc80-4cc7-989f-76f3acf9ab10", Message: strings.Repeat("x", hostspec.MaxMessageBytes+1)}).Validate(); err == nil {
		t.Fatal("oversized message")
	}
}

func TestShutdownRequiresConfirmedStopAfterLostConnection(t *testing.T) {
	mismatch := errors.New("different UUID")
	for _, final := range []error{nil, mismatch} {
		checks := 0
		err := waitStopped(context.Background(), func() (string, error) {
			checks++
			switch checks {
			case 1:
				return "", fmt.Errorf("read: %w", syscall.ECONNRESET)
			case 2:
				return "", io.EOF
			case 3:
				return "running", nil
			case 4:
				return "stopped", final
			default:
				t.Fatal("unexpected retry")
				return "", nil
			}
		}, 0)
		if checks != 4 || err != final {
			t.Fatal(checks, err)
		}
	}
}

func TestInternetQMPOnlyResumesAfterIsolation(t *testing.T) {
	const handshake = "{\"execute\":\"qmp_capabilities\"}\n{\"execute\":\"query-uuid\"}\n"
	const linkUp = `{"arguments":{"name":"internet","up":true},"execute":"set_link"}` + "\n"
	const linkDown = `{"arguments":{"name":"internet","up":false},"execute":"set_link"}` + "\n"
	const resume = `{"execute":"cont"}` + "\n"
	const ok = `{"return":{}}`
	for _, tc := range []struct {
		action, id, answer, want string
		wantError                bool
	}{
		{internetOn, "vm", ok, linkUp, false},
		{internetOff, "vm", ok, linkDown, false},
		{bootOffline, "vm", ok + ok, linkDown + resume, false},
		{bootOffline, "vm", `{"error":{"class":"DeviceNotFound"}}`, linkDown, true},
		{bootOffline, "other", "", "", true},
	} {
		stream := strings.NewReader(fmt.Sprintf(`{"QMP":{}}{"return":{}}{"return":{"UUID":"%s"}}`, tc.id) + tc.answer)
		var sent bytes.Buffer
		_, err := qmpCommand(struct {
			io.Reader
			io.Writer
		}{stream, &sent}, "vm", tc.action)
		if (err != nil) != tc.wantError || sent.String() != handshake+tc.want {
			t.Fatalf("QMP %s: %v, %s", tc.action, err, sent.String())
		}
	}
}
