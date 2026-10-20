package worker

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/hiepnv/crawl-ecomerce-golang/cmd/allegro-service/internal/crawler"
	"github.com/hiepnv/crawl-ecomerce-golang/pkg/rabbitmq"
)

// JobMessage is what api-gateway puts on allegro.jobs. A URL rather than a
// keyword: Allegro's listing URL carries filters, sort order and pagination
// that a keyword cannot express, and the caller usually already has the URL.
type JobMessage struct {
	JobID string `json:"job_id"`
	URL   string `json:"url"`
}

type CompletedMessage struct {
	JobID string `json:"job_id"`
}

// Consumer reads allegro.jobs, fetches the listing through a real browser,
// stores every offer in allegro_raw and publishes crawl.completed.allegro.
type Consumer struct {
	DB        *sql.DB
	Crawler   crawler.Client
	Publisher *rabbitmq.Publisher

	// Timeout bounds one fetch. Generous by default: a listing page is ~3.3MB
	// and the fetcher deliberately sits through DataDome's redirect with
	// several settle attempts before concluding anything.
	Timeout time.Duration
}

func (c *Consumer) HandleMessage(body []byte) error {
	var msg JobMessage
	if err := json.Unmarshal(body, &msg); err != nil {
		return fmt.Errorf("worker: unmarshal job message: %w", err)
	}
	if msg.URL == "" {
		c.markFailed(context.Background(), msg.JobID)
		return fmt.Errorf("worker: job %s has no url", msg.JobID)
	}

	timeout := c.Timeout
	if timeout == 0 {
		timeout = 5 * time.Minute
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	res, err := c.Crawler.Fetch(ctx, msg.URL)
	if err != nil {
		// A challenged profile cannot be fixed by retrying: the session is dead
		// until a human re-solves it. Requeueing would spin the job forever and
		// bury the one message the operator needs to see, so let it
		// dead-letter instead.
		if errors.Is(err, crawler.ErrChallenged) {
			c.markFailed(ctx, msg.JobID)
			return fmt.Errorf("worker: allegro session needs a human re-solve (see crawler/solve.py): %w", err)
		}
		c.markFailed(ctx, msg.JobID)
		return fmt.Errorf("worker: fetch listing: %w", err)
	}

	for _, o := range res.Offers {
		raw, err := json.Marshal(o)
		if err != nil {
			c.markFailed(ctx, msg.JobID)
			return fmt.Errorf("worker: marshal offer: %w", err)
		}

		if _, err := c.DB.ExecContext(ctx,
			`INSERT INTO allegro_raw (job_id, offer_id, product_id, title, price, price_with_delivery,
			                          currency, rating, reviews_count, bought_recently, super_seller,
			                          smart, delivery, sponsored, position, page, product_url, raw)
			 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)`,
			msg.JobID, o.OfferID, o.ProductID, o.Title, o.Price, o.PriceWithDelivery,
			o.Currency, o.Rating, o.ReviewCount, o.BoughtRecently, o.SuperSeller,
			o.Smart, o.Delivery, o.Sponsored, o.Position, 1, o.URL, raw,
		); err != nil {
			c.markFailed(ctx, msg.JobID)
			return fmt.Errorf("worker: insert allegro_raw: %w", err)
		}
	}

	if _, err := c.DB.ExecContext(ctx,
		`UPDATE jobs SET status = 'crawled', updated_at = now() WHERE id = $1`, msg.JobID,
	); err != nil {
		c.markFailed(ctx, msg.JobID)
		return fmt.Errorf("worker: update job status: %w", err)
	}

	payload, err := json.Marshal(CompletedMessage{JobID: msg.JobID})
	if err != nil {
		return fmt.Errorf("worker: marshal completed message: %w", err)
	}
	if err := c.Publisher.Publish(ctx, "crawl.completed.allegro", payload); err != nil {
		return fmt.Errorf("worker: publish completed event: %w", err)
	}
	return nil
}

// markFailed best-effort sets jobs.status = 'failed'. Any error here is logged
// and swallowed so it never masks the original failure.
func (c *Consumer) markFailed(ctx context.Context, jobID string) {
	if c.DB == nil || jobID == "" {
		return
	}
	if _, err := c.DB.ExecContext(ctx,
		`UPDATE jobs SET status = 'failed', updated_at = now() WHERE id = $1`, jobID,
	); err != nil {
		fmt.Println("worker: markFailed error:", err)
	}
}
