-- WRDS PostgreSQL, CIZ. Bind start and stop as ISO dates, one month at a time.
-- Keep this as a separate extract. Do not join just on permno when a date is required.
SELECT permno, dlycaldt, dlydelflg, dlyprc, dlyprcflg, dlycap, dlycapflg,
       dlyret, dlyretx, dlyretmissflg, dlydistretflg, dlyvol,
       dlyopen, dlyclose, dlyhigh, dlylow, dlybid, dlyask,
       dlyprevdt, dlyprevprc, dlyprevprcflg, dlyretdurflg,
       dlyfacprc, dlyorddivamt, dlynonorddivamt
FROM crsp.stkdlysecuritydata
WHERE dlycaldt >= CAST(%(start)s AS date)
  AND dlycaldt < CAST(%(stop)s AS date)
ORDER BY dlycaldt, permno
