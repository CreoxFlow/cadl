# CADL v9.0.0 Language Tour

CADL compiles statically typed source files directly to native C99 binaries via `cadlc`.

## Core Types & Collections
- **Primitives**: `i32`, `i64`, `f32`, `f64`, `bool`, `str`, `ptr`, `void`
- **Fixed-size stack arrays**: `[T; N]` with repeat literals `[0; 8]`, `.len`, value semantics, and bounds checks
- **Dynamic containers**: `vec<T>`, `map<K, V>`, `pool<T>` + `handle<T>`, `soa<T>`
- **Error & Option types**: `Option<T>` (`Some`, `None`) and `Result<T, E>` (`Ok`, `Err`) with `?` propagation and `match`
- **Concurrency**: Typed bounded channels `chan<T>(cap)` and `spawn { ... }` returning `Task<T>` handles (`.join()`)

## Control Flow & Ergonomics
```cadl
let pi: f64 = 3.14159;
println(f"pi = {pi:.2f}, hex = 0x{255:04X}");

for i in 0..=10 {
    // inclusive range 0 through 10
}

for idx, val in items {
    // indexed iteration over vec<T>, [T; N], or chan<T>
}

'outer: for r in 0..5 {
    for c in 0..5 {
        if r == 2 && c == 3 { break 'outer; }
    }
}
```

## Modules & Visibility
- Top-level `fn`, `struct`, `enum`, `const`, `type`, `trait`/`interface`, and `impl` methods are private by default; prefix with `pub` to export.
- `import math_mod` or `import math_mod as m` binds a module namespace (`m.add(1, 2)`).
- `from math_mod import add, PI as MY_PI` selectively imports exported symbols.
- Diamond imports are deduplicated automatically.

## Resource Cleanup & Generics
- `defer { ... }` runs deterministically on scope exit, early `return`, `break 'label`, and `?` propagation.
- Supports generic functions/structs, `impl` blocks, `trait`/`interface` + `dyn Trait` dispatch, and closures (`|x| x * 2`).
