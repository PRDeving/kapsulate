package qemu

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/PRDeving/kapsulate/pkg/hostspec"
	files "github.com/PRDeving/kapsulate/pkg/state"
)

const (
	sleepTag        = "kapsulate-idle"
	sleepFile       = "hibernate.json"
	restoringFile   = "restoring.json"
	snapshotTimeout = 5 * time.Minute
)

type savedSession struct {
	UUID      string             `json:"uuid"`
	Resources hostspec.Resources `json:"resources"`
}

func (m machine) saved() (bool, error) {
	// Do not guess whether a guest ran after an interrupted cont.
	if _, err := os.Lstat(m.path(restoringFile)); !os.IsNotExist(err) {
		if err != nil {
			return false, err
		}
		return false, errors.New("restore interrupted. Check QEMU status before continuing")
	}
	var s savedSession
	err := files.ReadJSON(m.path(sleepFile), &s)
	if os.IsNotExist(err) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	if m.Mode != "empty" || s.UUID != m.UUID || s.Resources != m.Resources {
		return false, errors.New("hibernated session does not match the node or its resources")
	}
	return true, nil
}

// HMP savevm/loadvm are synchronous. Unlike QMP snapshot jobs, their result
// includes any failure as text, even when the QMP wrapper reports success.
func (m privateMachine) Hibernate(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	conn, err := m.dialMonitor(snapshotTimeout)
	if err != nil {
		return err
	}
	if conn == nil {
		return errors.New("QEMU must be running to hibernate")
	}
	defer conn.Close()
	c, err := connectMonitor(conn, m.UUID)
	if err != nil {
		return err
	}
	if err = m.saveSession(c); err != nil {
		return err
	}
	// Never resume the source after committing a snapshot. A lost quit
	// acknowledgement is harmless only if QEMU really exited.
	_, quitErr := c.execute("quit", nil)
	wait, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
	defer cancel()
	if err = waitStopped(wait, m.Status, 100*time.Millisecond); err != nil {
		return errors.Join(err, quitErr)
	}
	return nil
}

func (m machine) saveSession(c *monitorClient) (err error) {
	if saved, e := m.saved(); e != nil {
		return e
	} else if saved {
		return errors.New("a hibernated session already exists")
	}
	if _, err = c.execute("stop", nil); err != nil {
		var rejected *qmpError
		if !errors.As(err, &rejected) {
			// A dropped reply does not tell us whether the CPU stopped.
			_, retryErr := m.qmp("cont")
			return errors.Join(err, retryErr)
		}
		return err
	}
	defer func() {
		if err != nil {
			// A failed save must not turn an idle timeout into a shutdown.
			if _, resumeErr := c.execute("cont", nil); resumeErr != nil {
				_, retryErr := m.qmp("cont")
				err = errors.Join(err, resumeErr, retryErr)
			}
		}
	}()
	if err = c.human("savevm " + sleepTag); err != nil {
		return err
	}
	if err = files.WriteJSON(m.path(sleepFile), savedSession{m.UUID, m.Resources}); err != nil {
		return errors.Join(err, c.human("delvm "+sleepTag))
	}
	return nil
}

func (m machine) restoreSession(c *monitorClient) error {
	if err := c.human("loadvm " + sleepTag); err != nil {
		return err
	}
	// Internet policy may have changed while sleeping. Apply it before
	// allowing even one restored instruction to run.
	if err := c.setInternet(m.Internet); err != nil {
		return err
	}
	// Retire the marker before running: never roll back later disk writes
	// by replaying the same snapshot after an interrupted cleanup.
	ready, restoring := m.path(sleepFile), m.path(restoringFile)
	if err := os.Rename(ready, restoring); err != nil {
		return err
	}
	if _, err := c.execute("cont", nil); err != nil {
		var rejected *qmpError
		if errors.As(err, &rejected) {
			return errors.Join(err, os.Rename(restoring, ready))
		}
		// If the reply was lost, do not roll back a running guest.
		state, checkErr := m.Status()
		if checkErr != nil || state != "running" {
			return errors.Join(err, checkErr)
		}
	}
	if err := os.Remove(restoring); err != nil {
		fmt.Fprintln(os.Stderr, "Confirm resume", m.UUID, err)
	}
	if err := c.human("delvm " + sleepTag); err != nil {
		fmt.Fprintln(os.Stderr, "Snapshot cleanup", m.UUID, err)
	}
	return nil
}

// An explicit stop (also used for restart) must let the guest flush its
// filesystem, including dirty pages present only in the saved RAM.
func (m privateMachine) Stop(ctx context.Context) error {
	saved, err := m.saved()
	if err != nil {
		return err
	}
	if saved {
		if err = m.Start(ctx, io.Discard); err != nil {
			return err
		}
	}
	return m.machine.Stop(ctx)
}

func (m privateMachine) Resize(ctx context.Context, next hostspec.Resources, out io.Writer) error {
	saved, err := m.saved()
	if err != nil {
		return err
	}
	if saved {
		return errors.New("hibernated session. Use node stop before changing resources")
	}
	return m.machine.Resize(ctx, next, out)
}

func (m machine) resume() error {
	conn, err := m.dialMonitor(snapshotTimeout)
	if err != nil {
		return err
	}
	if conn == nil {
		return errors.New("QEMU must be running to restore the session")
	}
	defer conn.Close()
	c, err := connectMonitor(conn, m.UUID)
	if err != nil {
		return err
	}
	return m.restoreSession(c)
}
