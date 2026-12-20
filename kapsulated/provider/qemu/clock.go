package qemu

import (
	"context"
	"io"
	"time"

	"github.com/PRDeving/kapsulate/kapsulated/provider"
)

// The KVM system clock pauses with the CPUs. The emulated RTC follows the
// host even offline. Arm a transient guest helper before freezing so signed
// reconnects, expiring SSH grants and wall-clock timers work after loadvm.
// The loop counts guest time, so it also expires if sleep is cancelled.
const armClock = `exec sudo -n systemd-run --quiet --collect --service-type=notify \
    -p TimeoutStartSec=5 -p CapabilityBoundingSet=CAP_SYS_TIME /usr/bin/python3 -I -c '
import os, socket, time
for i in range(120):
    with open("/sys/class/rtc/rtc0/since_epoch") as rtc:
        now = int(rtc.read())
    if now > time.time() + 1:
        time.clock_settime(time.CLOCK_REALTIME, now)
    if i == 0:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"READY=1", os.environ["NOTIFY_SOCKET"])
    time.sleep(0.25)
'`

func (m privateMachine) PrepareHibernate(ctx context.Context, authorize provider.AuthorizeSSH) error {
	ctx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	return m.ssh(ctx, authorize, nil, io.Discard, io.Discard, armClock)
}
