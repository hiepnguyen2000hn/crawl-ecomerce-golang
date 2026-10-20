package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"time"

	"github.com/hiepnv/crawl-ecomerce-golang/cmd/allegro-service/internal/crawler"
	"github.com/hiepnv/crawl-ecomerce-golang/cmd/allegro-service/internal/worker"
	"github.com/hiepnv/crawl-ecomerce-golang/pkg/db"
	"github.com/hiepnv/crawl-ecomerce-golang/pkg/rabbitmq"

	"github.com/zeromicro/go-zero/core/conf"
)

type Config struct {
	Postgres struct {
		DSN string
	}
	RabbitMQ struct {
		URL      string
		Exchange string
	}
	Allegro struct {
		// Python interpreter with playwright installed.
		Python string
		// Path to crawler/fetch.py.
		Script string
		// Chrome profile that has solved the DataDome challenge. Seed it with
		// crawler/solve.py on a machine with a display, then copy it here.
		ProfileDir string
		// Optional. The IP was measured not to matter for DataDome, so this is
		// for egress policy only, not evasion.
		Proxy string `json:",optional"`
		// Wrap the browser in xvfb-run. Must be true on a headless server:
		// headless Chrome is blocked by DataDome even with a valid session.
		Xvfb bool `json:",default=true"`
		// Seconds allowed for one listing fetch.
		TimeoutSeconds int `json:",default=300"`
	}
}

var configFile = flag.String("f", "etc/allegro.yaml", "the config file")

func main() {
	flag.Parse()

	var c Config
	conf.MustLoad(*configFile, &c, conf.UseEnv())

	// Fail at boot rather than on the first job. Without a solved profile every
	// fetch returns DataDome's challenge shell, and the resulting stream of
	// dead-lettered jobs is a confusing way to learn that a directory is
	// missing. There is no fallback to probe for: the cleared session cannot be
	// recreated without a human.
	if c.Allegro.ProfileDir == "" {
		panic("allegro-service: Allegro.ProfileDir is empty -- seed one with crawler/solve.py")
	}
	if st, err := os.Stat(c.Allegro.ProfileDir); err != nil || !st.IsDir() {
		panic(fmt.Sprintf(
			"allegro-service: Allegro.ProfileDir %q is not a directory (%v).\n"+
				"Allegro is behind DataDome: a human must solve the challenge once with\n"+
				"crawler/solve.py on a desktop, then the profile directory gets copied here.\n"+
				"The cleared session cannot be exported as a file -- only the profile dir works.",
			c.Allegro.ProfileDir, err))
	}

	conn, err := db.Connect(c.Postgres.DSN)
	if err != nil {
		panic(err)
	}
	defer conn.Close()

	publisher, err := rabbitmq.NewPublisher(rabbitmq.Config{URL: c.RabbitMQ.URL, Exchange: c.RabbitMQ.Exchange})
	if err != nil {
		panic(err)
	}
	defer publisher.Close()

	// Deliberately no Concurrency: Chrome refuses to open one profile directory
	// twice at the same time, and there is exactly one solved profile. Running
	// jobs in parallel would need one solved profile per worker, each costing a
	// human captcha solve.
	consumer, err := rabbitmq.NewConsumer(rabbitmq.Config{URL: c.RabbitMQ.URL, Exchange: c.RabbitMQ.Exchange})
	if err != nil {
		panic(err)
	}
	defer consumer.Close()

	w := &worker.Consumer{
		DB: conn,
		Crawler: crawler.NewSubprocess(crawler.Config{
			Python:     c.Allegro.Python,
			Script:     c.Allegro.Script,
			ProfileDir: c.Allegro.ProfileDir,
			Proxy:      c.Allegro.Proxy,
			Xvfb:       c.Allegro.Xvfb,
		}),
		Publisher: publisher,
		Timeout:   time.Duration(c.Allegro.TimeoutSeconds) * time.Second,
	}

	fmt.Printf("allegro-service: consuming allegro.jobs (profile=%s xvfb=%v)\n",
		c.Allegro.ProfileDir, c.Allegro.Xvfb)
	if err := consumer.Consume(context.Background(), "allegro.jobs", "allegro.jobs", w.HandleMessage); err != nil {
		fmt.Println("allegro-service consumer stopped:", err)
	}
}
