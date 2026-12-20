package qemu

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"syscall"
	"time"

	files "github.com/PRDeving/kapsulate/pkg/state"
)

// Find the last N lines without loading an unbounded guest console into memory.
func tailOffset(log io.ReaderAt, size int64, lines int) (int64, error) {
	var buf [32768]byte
	for end := size; end > 0; {
		start := max(int64(0), end-int64(len(buf)))
		chunk := buf[:end-start]
		if _, err := log.ReadAt(chunk, start); err != nil {
			return 0, err
		}
		for i := len(chunk) - 1; i >= 0; i-- {
			pos := start + int64(i)
			if chunk[i] == '\n' && pos != size-1 {
				lines--
				if lines == 0 {
					return pos + 1, nil
				}
			}
		}
		end = start
	}
	return 0, nil
}

func (m machine) Logs(ctx context.Context, lines int, follow bool, out io.Writer) error {
	f, err := os.OpenFile(m.path("console.log"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return errors.New("invalid console log")
	}
	if lines == 0 {
		lines = 100
	}
	offset, err := tailOffset(f, info.Size(), lines)
	if err != nil {
		return err
	}
	if file, ok := out.(*os.File); ok {
		if dest, err := file.Stat(); err == nil && dest.Mode()&os.ModeCharDevice != 0 {
			out = terminalLog{out}
		}
	}
	for {
		if info.Size() < offset {
			offset = 0
		}
		if _, err := io.Copy(out, io.NewSectionReader(f, offset, info.Size()-offset)); err != nil {
			return err
		}
		offset = info.Size()
		if !follow || info.Sys().(*syscall.Stat_t).Nlink == 0 {
			return nil
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(300 * time.Millisecond):
		}
		info, err = f.Stat()
		if err != nil {
			return err
		}
	}
}

// Guest or bootloader output may contain terminal control sequences. Keep
// redirected logs byte-for-byte, but never execute escape sequences on a TTY.
type terminalLog struct{ out io.Writer }

func (w terminalLog) Write(p []byte) (int, error) {
	clean := bytes.Clone(p)
	for i, c := range clean {
		if c < 32 && c != '\n' && c != '\t' && c != '\r' {
			clean[i] = '?'
		}
	}
	return w.out.Write(clean)
}

// Keep QEMU's open O_APPEND descriptor while bounding diagnostic history.
const maxConsoleSize = 16 << 20
const consoleTailSize = 64 << 10

func (m machine) trimConsole() error {
	f, err := os.OpenFile(m.path("console.log"), os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	stat := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || stat.Nlink != 1 || stat.Uid != uint32(os.Getuid()) {
		return errors.New("invalid console log")
	}
	if info.Size() < maxConsoleSize {
		return nil
	}
	tail := make([]byte, consoleTailSize)
	if _, err := f.ReadAt(tail, info.Size()-consoleTailSize); err != nil {
		return err
	}
	if err := files.WritePrivate(f.Name()+".1", tail); err != nil {
		return err
	}
	return f.Truncate(0)
}
