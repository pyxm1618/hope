-- Rows predating this migration were sold under the original checkout contract.
ALTER TABLE orders ADD COLUMN product_version smallint NOT NULL DEFAULT 1
    CHECK (product_version IN (1, 2));
