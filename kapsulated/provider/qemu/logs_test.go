package qemu

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"strings"
	"testing"
	"time"
)

func TestConsoleTail(t *testing.T) {
	long := strings.Repeat("x", 70000)
	for _, tc := range []struct {
		input string
		n     int
		want  string
	}{
		{"", 2, ""}, {"one\ntwo\n", 1, "two\n"}, {"one\n\ntwo", 2, "\ntwo"},
		{"one\n" + long + "\nthree\n", 2, long + "\nthree\n"}, {"one", 4, "one"},
	} {
		offset, err := tailOffset(strings.NewReader(tc.input), int64(len(tc.input)), tc.n)
		must(t, err)
		if tc.input[offset:] != tc.want {
			t.Fatal(offset)
		}
	}
}

func TestConsoleFollowStopsOnCancellationAndRejectsLinks(t *testing.T) {
	m := machine{}
	m.Dir = t.TempDir()
	path := m.path("console.log")
	must(t, os.Symlink("/dev/null", path))
	if m.Logs(context.Background(), 1, false, io.Discard) == nil {
		t.Fatal("followed symlink")
	}
	must(t, os.Remove(path))
	must(t, os.WriteFile(path, []byte("before\nfirst\n"), 0600))
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	reader, writer := io.Pipe()
	defer reader.Close()
	done := make(chan error, 1)
	go func() { err := m.Logs(ctx, 1, true, writer); writer.Close(); done <- err }()
	read := func(want string) {
		t.Helper()
		buf := make([]byte, len(want))
		_, err := io.ReadFull(reader, buf)
		must(t, err)
		if !bytes.Equal(buf, []byte(want)) {
			t.Fatal(string(buf))
		}
	}
	read("first\n")
	f, err := os.OpenFile(path, os.O_APPEND|os.O_WRONLY, 0600)
	must(t, err)
	_, err = f.WriteString("second\n")
	must(t, err)
	must(t, f.Close())
	read("second\n")
	cancel()
	if err := <-done; !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}

func TestConsoleDoesNotPassEscapesToTerminal(t *testing.T) {
	var b bytes.Buffer
	raw := []byte("line\x1b[2J\a\n")
	_, err := (terminalLog{&b}).Write(raw)
	must(t, err)
	if b.String() != "line?[2J?\n" || raw[4] != 27 {
		t.Fatal(b.String())
	}
}
