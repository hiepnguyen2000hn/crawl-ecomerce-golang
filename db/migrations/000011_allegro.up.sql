ALTER TABLE jobs DROP CONSTRAINT jobs_type_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_type_check CHECK (type IN ('fbads', 'trend', 'amazon', 'china1688', 'reddit', 'reddit_api', 'allegro'));

CREATE TABLE allegro_raw (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL REFERENCES jobs(id),
    offer_id TEXT,
    product_id TEXT,
    title TEXT,
    price NUMERIC,
    price_with_delivery NUMERIC,
    currency TEXT,
    rating NUMERIC,
    reviews_count INTEGER,
    bought_recently INTEGER,
    super_seller BOOLEAN,
    smart BOOLEAN,
    delivery TEXT,
    sponsored BOOLEAN,
    position INTEGER,
    page INTEGER,
    product_url TEXT,
    raw JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- offer_id is Allegro's natural key but it is absent on ~2% of listing cards
-- (measured 120/122), so it cannot be NOT NULL or UNIQUE. Index only.
CREATE INDEX allegro_raw_offer_id_idx ON allegro_raw (offer_id);
CREATE INDEX allegro_raw_job_id_idx ON allegro_raw (job_id);
