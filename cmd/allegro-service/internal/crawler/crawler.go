// Package crawler runs the Playwright fetcher that Allegro requires.
//
// Allegro cannot be fetched over plain HTTP the way the other marketplaces in
// this repo are. It sits behind DataDome, which serves a ~1.5KB challenge shell
// to any session that has never solved a challenge -- so pkg/crawl4ai and any
// Go HTTP client get the shell, never the products. Measured 2026-10-20; see
// this service's README for the full evidence table.
//
// That forces a real browser driven by a human-seeded profile, which is why
// this shells out to Python/Playwright instead of staying in Go.
package crawler

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"strings"
)

// ErrChallenged means DataDome served its challenge shell: the profile's
// session is gone and a human has to re-solve it. Retrying the same job on the
// same profile cannot succeed, so callers must not requeue on this.
var ErrChallenged = errors.New("crawler: datadome challenge, profile needs a human re-solve")

// ErrEmpty means a real page came back with zero product cards -- a dead URL,
// or Allegro changed its markup. Distinct from ErrChallenged because the
// operator action is completely different: look at the parser, not the session.
var ErrEmpty = errors.New("crawler: page loaded but no offers parsed")

// Exit codes agreed with crawler/fetch.py.
const (
	exitOK         = 0
	exitChallenged = 2
	exitEmpty      = 3
	exitUsage      = 4
)

// Offer is one product card off a listing page. Several fields are pointers
// because they are legitimately absent on a sizeable minority of cards -- a
// product with no reviews has no rating, one with no estimate has no delivery
// text. Measured fill rates over 122 offers: title/url/price 122/122,
// offer_id 120/122, price_with_delivery 95/122, rating 83/122,
// bought_recently 67/122. Using zero values here would silently turn "unknown"
// into "0 PLN, 0 stars", which is worse than null in the database.
type Offer struct {
	Position          int      `json:"position"`
	ProductID         *string  `json:"product_id"`
	OfferID           *string  `json:"offer_id"`
	Title             *string  `json:"title"`
	URL               *string  `json:"url"`
	Price             *float64 `json:"price"`
	PriceWithDelivery *float64 `json:"price_with_delivery"`
	Currency          *string  `json:"currency"`
	Rating            *float64 `json:"rating"`
	ReviewCount       *int     `json:"review_count"`
	BoughtRecently    *int     `json:"bought_recently"`
	SuperSeller       bool     `json:"super_seller"`
	Smart             bool     `json:"smart"`
	Delivery          *string  `json:"delivery"`
	Sponsored         bool     `json:"sponsored"`
}

// Result is what fetch.py prints on stdout.
type Result struct {
	URL    string  `json:"url"`
	Bytes  int     `json:"bytes"`
	Offers []Offer `json:"offers"`
}

// Client fetches one Allegro listing URL.
type Client interface {
	Fetch(ctx context.Context, url string) (*Result, error)
}

// Config is everything the subprocess needs.
type Config struct {
	// Python is the interpreter that has playwright installed.
	Python string
	// Script is the path to crawler/fetch.py.
	Script string
	// ProfileDir is a Chrome profile that has solved the challenge. Seed it
	// with crawler/solve.py on a desktop and copy it here.
	ProfileDir string
	// Proxy is optional. The IP was measured not to matter -- a Tokyo
	// datacenter proxy passed -- so this exists for egress policy, not evasion.
	Proxy string
	// Xvfb wraps the command in xvfb-run. Required on a server: headless Chrome
	// is blocked by DataDome (measured, same profile and IP), so the browser has
	// to be headed, which needs a display.
	Xvfb bool
}

// Subprocess runs fetch.py once per URL.
//
// One process per fetch, rather than a long-lived browser: a crashed or
// challenged browser cannot then poison later jobs, and the profile directory
// is only locked for the duration of one fetch. Chrome refuses to open the same
// profile twice concurrently, so this also makes the lock explicit instead of
// surfacing as a confusing launch error under concurrency.
type Subprocess struct {
	Cfg Config
}

func NewSubprocess(cfg Config) *Subprocess {
	return &Subprocess{Cfg: cfg}
}

func (s *Subprocess) Fetch(ctx context.Context, url string) (*Result, error) {
	name, args := s.command(url)

	cmd := exec.CommandContext(ctx, name, args...)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr

	err := cmd.Run()
	code := cmd.ProcessState.ExitCode()

	switch code {
	case exitOK:
		// fall through to parsing
	case exitChallenged:
		return nil, fmt.Errorf("%w: %s", ErrChallenged, trimErr(stderr.String()))
	case exitEmpty:
		return nil, fmt.Errorf("%w: %s", ErrEmpty, trimErr(stderr.String()))
	case exitUsage:
		return nil, fmt.Errorf("crawler: fetch.py usage error: %s", trimErr(stderr.String()))
	default:
		// -1 covers a killed process, which is what a ctx timeout looks like.
		return nil, fmt.Errorf("crawler: fetch.py exit %d: %v: %s", code, err, trimErr(stderr.String()))
	}

	var res Result
	if err := json.Unmarshal(stdout.Bytes(), &res); err != nil {
		return nil, fmt.Errorf("crawler: decode fetch.py output: %w", err)
	}
	return &res, nil
}

// command builds the argv, kept separate so tests can assert on it without
// running a browser.
func (s *Subprocess) command(url string) (string, []string) {
	args := []string{
		s.Cfg.Script,
		url,
		"--profile", s.Cfg.ProfileDir,
	}
	if s.Cfg.Proxy != "" {
		args = append(args, "--proxy", s.Cfg.Proxy)
	}

	argv := append([]string{s.Cfg.Python}, args...)
	if s.Cfg.Xvfb {
		// -a picks a free display number; without it concurrent runs collide.
		return "xvfb-run", append([]string{"-a"}, argv...)
	}
	return argv[0], argv[1:]
}

// trimErr keeps stderr readable in a log line: fetch.py writes multi-line
// explanations, and the first lines carry the useful part.
func trimErr(s string) string {
	s = strings.TrimSpace(s)
	if len(s) > 600 {
		return s[:600] + "..."
	}
	return s
}
