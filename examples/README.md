# Example programs

The website offers fifteen C17 packages. Each directory contains `main.c`, a
`submission.json` manifest, and input/output fixtures under `tests/`.

- `sum-array`: read a count (0–200,000) and that many integers (−1,000,000–1,000,000).
  Print their sum.
- `dot-product`: read a count (0–200,000), then that many pairs of integers
  (−1,000,000–1,000,000). Print the sum of the pairwise products.
- `array-stats`: read a count (1–200,000) and that many integers
  (−1,000,000–1,000,000). Print the minimum, maximum, and sum, separated by spaces.
- `matrix-multiply`: read a size (1–128), then two square integer matrices in row
  order (entries −1,000–1,000). Print their product, one row per line with
  space-separated entries.
- `prefix-sum`: read a count (1–128,000) and that many integers
  (−1,000,000–1,000,000). Print the inclusive running totals on one line.
- `histogram`: read a count (0–200,000) and that many digits (0–9). Print ten
  frequencies, one for each digit in ascending order.
- `insertion-sort`: read a count (1–8,192) and that many integers
  (−1,000,000–1,000,000). Print them in ascending order, retaining duplicates.
- `linear-search`: read a count (0–200,000), a target, then that many integers
  (target and values −1,000,000–1,000,000). Print the first zero-based matching
  index, or −1 if absent.
- `convolution`: read a length (1–1,024), then two sequences of that length
  (entries −1,000–1,000). Print their full discrete convolution of length 2n−1.
- `sum-array-slow`: **correct but intentionally inefficient**. Read a count
  (0–16,384) and that many integers (−1,000,000–1,000,000); print their sum.
  It unnecessarily bubble-sorts the array first, using quadratic work where a
  linear sum suffices. Its expected outputs are correct and verification should
  pass, including totals larger than a signed 32-bit integer.

- `prefix-sum-slow`: **correct but intentionally inefficient**. Read a count
  (0–16,384) and that many integers (−1,000,000–1,000,000). Print inclusive prefix
  sums. Each prefix is recomputed from the start, taking O(n²) work; a running
  accumulator needs O(n).
- `distinct-count-slow`: **correct but intentionally inefficient**. Read a count
  (0–16,384) and that many integers (−1,000,000–1,000,000). Print the number of
  distinct values. Every value is compared with all earlier values, taking O(n²)
  work; sorting and scanning can reduce this to O(n log n).
- `inversion-count-slow`: **correct but intentionally inefficient**. Read a count
  (0–16,384) and that many integers (−1,000,000–1,000,000). Count pairs of indices
  i < j with value[i] > value[j]; equal values do not count. Testing every pair
  takes O(n²) work; merge-sort-based counting can achieve O(n log n).
- `sum-array-unused-variables`: read a count (0–200,000) and that many integers
  (−1,000,000–1,000,000). Print their sum while also accumulating the sum of
  magnitudes and the number of zeros. An optimizing compiler can already remove
  both unused computations.
- `count-negatives-reparsed`: read a count (0–200,000) and that many integers
  (−1,000,000–1,000,000). Print the number of negative values. The program
  formats every validated integer as decimal text and parses it back before
  testing its sign.

Each package has three larger correctness fixtures, and `benchmark_test_ids`
selects those cases for benchmarking.

- Ordinary array sum and statistics: 200,000 elements per case,
  covering mixed signs, repeated large values, and descending values.
- Prefix sums: 128,000 elements per case, with bounded prefix magnitudes to keep
  complete output below 1 MiB.
- Slow array sum: 16,384 elements per case, including descending input to exercise
  bubble sort at its supported maximum.
- Slow prefix sums, distinct counts, and inversion counts: 16,384 elements per case,
  the supported maximum for each program.
- Array sum with unused variables: 16,384 elements per case, covering a sum
  beyond 32-bit range, mixed signs, and descending input.
- Negative count with redundant parsing: 16,384 elements per case, covering
  mixed signs, exclusively negative input, and nonnegative input with zeros.
- Dot product: 200,000 pairs per case, covering mixed signs, large products, and
  cancellation.
- Histogram and search: 200,000 elements per case, covering skewed distributions,
  repeated digits, missing targets, and late matches as appropriate.
- Insertion sort: 8,192 elements per case, including descending values and duplicates.
- Matrix multiplication: two 128×128 matrices per case (16,384 entries each), using
  dense, identity, and zero right-hand matrices.
- Convolution: 1,024 elements per sequence, the maximum allowed by the expanded
  program. Cases cover mixed signs, large values, and an impulse sequence.

Output allowances are rounded up to fit complete expected output, within the
existing 1 MiB cap. The ordinary prefix-sum fixtures use smaller value magnitudes
to accommodate 128,000 running totals. Quadratic examples and insertion sort use
a ten-second execution limit; other examples retain two seconds. Fixture sizes
alone do not guarantee a statistically reliable improvement; the measured
candidate must still pass the benchmark policy.

Small cases remain for empty inputs, single elements, and other edge conditions.
The larger fixtures are reproducible with Python integer reference calculations:

```sh
.venv/bin/python tools/generate_web_example_fixtures.py
.venv/bin/python -m pytest tests/test_web_example_programs.py -q
```

New runs use a 0.5 ms minimum median runtime; noise and statistical improvement
checks still apply. The quadratic examples have a 10-second run limit to allow
verification of the larger fixtures, including sanitizer execution.

All totals use 64-bit integers in the C programs. These are demonstration
workloads; benchmark results still depend on the execution environment.

Choose an example from the webpage to preview and run it, or submit its directory
through the CLI, for example:

```sh
./project client submit examples/dot-product --request-file var/client/dot-product.json --wait
```

Other subdirectories contain specialized correctness, CPU transformation, CUDA,
and benchmark workloads used by the development suite.
