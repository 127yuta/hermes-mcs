-- Keep only separate frequency distributions, without an insertion sequence or a per-registration row.
CREATE TABLE pharmacy_rx_entry_stats (
    origin TEXT NOT NULL CHECK (origin IN ('blank','previous','list','copy')),
    mode TEXT NOT NULL CHECK (mode IN ('','same','days','edit')),
    metric TEXT NOT NULL CHECK (metric IN ('seconds','keys')),
    amount INTEGER NOT NULL CHECK (amount BETWEEN 0 AND 100000),
    frequency INTEGER NOT NULL CHECK (frequency > 0),
    PRIMARY KEY (origin, mode, metric, amount)
) WITHOUT ROWID;
