.PHONY: image release test
image:
	./scripts/build-image
	cd build && sha256sum runtime-linux-amd64.qcow2 > runtime-linux-amd64.qcow2.sha256

release: image
	test "$$(stat -c %s build/runtime-linux-amd64.qcow2)" -lt 2147483648
	cd build && sha256sum -c runtime-linux-amd64.qcow2.sha256

test:
	python3 -m unittest discover -s tests
	for file in scripts/* vm/build-guest vm/setup app/kapsulate-shell app/session-env app/bashrc; do bash -n "$$file" || exit 1; done
