package crawler

import (
	"strings"
	"testing"
)

// The argv is the whole contract with fetch.py, and two parts of it are easy to
// break silently: dropping the xvfb wrapper (which makes Chrome headless and
// therefore blocked by DataDome) and dropping -a (which makes concurrent runs
// collide on one display number).
func TestCommand_XvfbWrapsTheInterpreter(t *testing.T) {
	s := NewSubprocess(Config{
		Python:     "/opt/venv/bin/python",
		Script:     "/app/crawler/fetch.py",
		ProfileDir: "/var/lib/allegro/profile",
		Xvfb:       true,
	})

	name, args := s.command("https://allegro.pl/listing?string=laptop")

	if name != "xvfb-run" {
		t.Fatalf("name = %q, want xvfb-run", name)
	}
	if args[0] != "-a" {
		t.Errorf("args[0] = %q, want -a so concurrent runs get distinct displays", args[0])
	}
	if args[1] != "/opt/venv/bin/python" {
		t.Errorf("args[1] = %q, want the interpreter right after xvfb-run flags", args[1])
	}
	joined := strings.Join(args, " ")
	if !strings.Contains(joined, "--profile /var/lib/allegro/profile") {
		t.Errorf("profile missing from argv: %q", joined)
	}
	if strings.Contains(joined, "--headless") {
		t.Errorf("argv must never pass --headless; DataDome blocks it: %q", joined)
	}
}

func TestCommand_NoXvfbRunsPythonDirectly(t *testing.T) {
	s := NewSubprocess(Config{Python: "python3", Script: "fetch.py", ProfileDir: "p"})

	name, args := s.command("https://allegro.pl/listing?string=x")

	if name != "python3" {
		t.Fatalf("name = %q, want python3", name)
	}
	if args[0] != "fetch.py" {
		t.Errorf("args[0] = %q, want the script", args[0])
	}
}

func TestCommand_ProxyOmittedWhenEmpty(t *testing.T) {
	s := NewSubprocess(Config{Python: "python3", Script: "fetch.py", ProfileDir: "p"})
	_, args := s.command("u")
	if strings.Contains(strings.Join(args, " "), "--proxy") {
		t.Error("--proxy passed with an empty value")
	}

	s = NewSubprocess(Config{Python: "python3", Script: "fetch.py", ProfileDir: "p",
		Proxy: "http://u:p@h:1"})
	_, args = s.command("u")
	if !strings.Contains(strings.Join(args, " "), "--proxy http://u:p@h:1") {
		t.Errorf("--proxy not forwarded: %v", args)
	}
}
