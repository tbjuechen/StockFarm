CREATE TABLE factor_correlations (
    pool TEXT NOT NULL,
    lhs TEXT NOT NULL,
    rhs TEXT NOT NULL CHECK(lhs < rhs),
    rho REAL,
    samples INTEGER NOT NULL,
    PRIMARY KEY(pool,lhs,rhs),
    FOREIGN KEY(pool,lhs) REFERENCES diagnosis_results(pool,key) ON DELETE CASCADE,
    FOREIGN KEY(pool,rhs) REFERENCES diagnosis_results(pool,key) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;
CREATE INDEX factor_correlations_rhs ON factor_correlations(pool,rhs);
