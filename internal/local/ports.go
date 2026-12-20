package local

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

type PortMapping struct {
	Local  int `json:"local"`
	Remote int `json:"remote"`
}

const MaxTunnels = 16

func parsePort(raw string) (int, error) {
	port, err := strconv.ParseUint(raw, 10, 16)
	if err != nil || port == 0 {
		return 0, fmt.Errorf("invalid port %q (1-65535)", raw)
	}
	return int(port), nil
}

func (op Operation) PortMappings() ([]PortMapping, error) {
	specs := strings.Split(op.Ports, " ")
	if len(specs) > MaxTunnels {
		return nil, fmt.Errorf("maximum of %d tunnels per node", MaxTunnels)
	}
	if op.Action == "unforward" && (len(specs) != 1 || strings.Contains(op.Ports, ":")) {
		return nil, errors.New("unforward requires one local port")
	}
	var ports []PortMapping
	seen := map[int]bool{}
	for _, spec := range specs {
		a, b, explicit := strings.Cut(spec, ":")
		l, err := parsePort(a)
		if err != nil {
			return nil, err
		}
		if seen[l] {
			return nil, fmt.Errorf("duplicate local port: %d", l)
		}
		seen[l] = true
		r := l
		if explicit {
			r, err = parsePort(b)
			if err != nil {
				return nil, err
			}
		}
		if op.Action == "forward" && r == 22 {
			return nil, errors.New("node port 22 is reserved for node ssh")
		}
		ports = append(ports, PortMapping{Local: l, Remote: r})
	}
	return ports, nil
}
