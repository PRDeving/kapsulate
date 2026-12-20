package local

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"strings"
	"syscall"
	"time"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
)

// Pass the caller's descriptors so SSH keeps the actual TTY.
func (e State) Request(op Operation) error {
	return e.RequestWithCode(op, nil)
}

// Registration returns one public confirmation code before the final reply.
func (e State) RequestWithCode(op Operation, show func(string)) error {
	conn, err := net.DialTimeout("unixpacket", e.Socket(), 2*time.Second)
	if err != nil {
		return fmt.Errorf("kapsulated unavailable: %w", err)
	}
	c := conn.(*net.UnixConn)
	defer c.Close()
	var body string
	if op.Action == "send" {
		if err := op.Validate(); err != nil {
			return err
		}
		// JSON escaping can expand a byte to six bytes. Keep large payloads
		// out of the control packet and below the kernel's datagram limit.
		if len(op.Message) > MaxPacket/8 {
			body, op.Message, op.MessageBytes = op.Message, "", len(op.Message)
		}
	}
	data, err := json.Marshal(op)
	if err != nil {
		return err
	}
	if len(data) > MaxPacket {
		return errors.New("request too large")
	}
	var rights []byte
	if op.Action == "ping" || op.Action == "shutdown" {
		c.SetDeadline(time.Now().Add(2 * time.Second))
	} else {
		rights = syscall.UnixRights(0, 1, 2)
	}
	if _, _, err = c.WriteMsgUnix(data, rights, nil); err != nil {
		return err
	}
	for len(body) > 0 {
		size := min(len(body), 64*1024)
		if _, err := c.Write([]byte(body[:size])); err != nil {
			return err
		}
		body = body[size:]
	}
	buf := make([]byte, 4096)
	n, err := c.Read(buf)
	if err != nil {
		return err
	}
	if op.Action == "host-register" && show != nil && strings.HasPrefix(string(buf[:n]), "device ") {
		show(strings.TrimPrefix(string(buf[:n]), "device "))
		n, err = c.Read(buf)
		if err != nil {
			return err
		}
	}
	if string(buf[:n]) != "ok" {
		return errors.New(string(buf[:n]))
	}
	return nil
}

// ReadMessage reassembles the optional body before the regular operation validation.
func (op *Operation) ReadMessage(c *net.UnixConn) error {
	if op.MessageBytes == 0 {
		return nil
	}
	if op.Action != "send" || op.Message != "" || op.MessageBytes < 0 || op.MessageBytes > hostspec.MaxMessageBytes {
		return errors.New("invalid message size")
	}
	body := make([]byte, op.MessageBytes)
	for offset := 0; offset < len(body); {
		n, _, flags, _, err := c.ReadMsgUnix(body[offset:], nil)
		if err != nil {
			return err
		}
		if n == 0 || flags&(syscall.MSG_TRUNC|syscall.MSG_CTRUNC) != 0 {
			return errors.New("invalid message packet")
		}
		offset += n
	}
	op.Message, op.MessageBytes = string(body), 0
	return nil
}

func (e State) Running() bool {
	return e.Ping() == nil
}

func (e State) Ping() error {
	return e.Request(Operation{Action: "ping"})
}
