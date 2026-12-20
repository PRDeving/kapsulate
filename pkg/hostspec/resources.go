package hostspec

import (
	"errors"
	"math"
)

// Zero means unspecified in a create or resize request.
type Resources struct {
	CPU        int `json:"cpu"`
	RAMMiB     int `json:"ram_mib"`
	StorageMiB int `json:"storage_mib"`
}

func DefaultResources() Resources {
	return Resources{CPU: 2, RAMMiB: 4096, StorageMiB: 32768}
}

func (r Resources) WithDefaults(defaults Resources) Resources {
	if r.CPU == 0 {
		r.CPU = defaults.CPU
	}
	if r.RAMMiB == 0 {
		r.RAMMiB = defaults.RAMMiB
	}
	if r.StorageMiB == 0 {
		r.StorageMiB = defaults.StorageMiB
	}
	return r
}

func (r Resources) Validate() error {
	// Q35 CPU limit and signed byte offsets for sizes expressed in MiB.
	if r.CPU < 0 || r.CPU > 4096 {
		return errors.New("--cpu must be between 1 and 4096")
	}
	if r.RAMMiB < 0 || r.RAMMiB > math.MaxInt64>>20 {
		return errors.New("--ram size out of range")
	}
	if r.StorageMiB < 0 || r.StorageMiB > math.MaxInt64>>20 {
		return errors.New("--storage size out of range")
	}
	return nil
}
