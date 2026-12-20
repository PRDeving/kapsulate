.PHONY: build cli daemon install release test
build: cli daemon

cli:
	CGO_ENABLED=0 go build -trimpath -o build/kapsulate ./kapsulate-cli

daemon:
	CGO_ENABLED=0 go build -trimpath -ldflags "-X main.agentOrigin=$(AGENT_ORIGIN) -X main.agentPublicKey=$(AGENT_PUBLIC_KEY)" -o build/kapsulated ./kapsulated

install: build
	./install.sh --local build/kapsulate $(INSTALL_FLAGS)

release: export GOOS := linux
release: export GOARCH := amd64
release: build
	mkdir -p dist
	cp build/kapsulate dist/kapsulate-linux-amd64
	cp build/kapsulated dist/kapsulated-linux-amd64
	cd dist && sha256sum kapsulate-linux-amd64 kapsulated-linux-amd64 > SHA256SUMS
	cp install.sh dist/install.sh
	./scripts/package-licenses

test: build
	go vet ./...
	go test ./...
	tests/test-cli
