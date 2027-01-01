# Engineering lessons

| ID | Failure | What to check |
|---|---|---|
| L1 | Token use without a price looks free when missing fields are summed as zero. | Check the unpriced count before relying on spend totals. The [example](../examples/demo.py) supplies one priced and one unpriced run. |
| L2 | A test can run without checking the result. Even a counted assertion can check a constant. | Use independent boundary cases and deliberately break the implementation. The optional [Rust gate](../scripts/extras/rust_asserts.py) only detects structural omissions. |
| L3 | A timed-out worker can keep a log open when Windows refuses process-tree termination. | Warn about surviving children, stop the direct worker and retry only transient sharing violations during test cleanup. See [cleanup regressions](../scripts/tests/test_cleanup.py). |
