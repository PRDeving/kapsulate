package local

import (
	"encoding/json"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

func TestSendMessageBytes(t *testing.T) {
	op := Operation{Action: "send", Target: "e84c0d80-fc80-4cc7-989f-76f3acf9ab10", Message: strings.Repeat("€", hostspec.MaxMessageBytes/3)}
	if err := op.Validate(); err != nil {
		t.Fatal(err)
	}
	for _, message := range []string{op.Message + "a", "\xff", "abc\x00"} {
		bad := op
		bad.Message = message
		if bad.Validate() == nil {
			t.Fatal("accepted invalid message")
		}
	}
	// The message crosses packet boundaries even inside individual UTF-8 sequences.
	state := State{Dir: t.TempDir()}
	server, err := net.ListenUnix("unixpacket", &net.UnixAddr{Name: state.Socket(), Net: "unixpacket"})
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	server.SetDeadline(time.Now().Add(5 * time.Second))
	done := make(chan error, 1)
	go func() { done <- state.Request(op) }()
	conn, err := server.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	buf := make([]byte, MaxPacket)
	n, err := conn.Read(buf)
	if err != nil {
		t.Fatal(err)
	}
	var got Operation
	if err := json.Unmarshal(buf[:n], &got); err != nil {
		t.Fatal(err)
	}
	if err := got.ReadMessage(conn); err != nil || got.Message != op.Message {
		t.Fatalf("read %d bytes: %v", len(got.Message), err)
	}
	if _, err := conn.Write([]byte("ok")); err != nil {
		t.Fatal(err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}
