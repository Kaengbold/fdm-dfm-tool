# Repeated loads (T-725)

**Source.** Ezeh, O. H. and Susmel, L. (2019), "Fatigue strength of additively manufactured polylactide (PLA): effect of raster angle and non-zero mean stresses", *International Journal of Fatigue* 126, 319–326. Accepted manuscript: https://eprints.whiterose.ac.uk/id/eprint/146276/ (read in full).

**What it says.**
- New tests plus two literature sets (Letcher and Waytashek; Afrose et al.), all printed flat on the bed, re-analysed together.
- Raster angle 0–45° (90° in the literature data), load ratio R from −1 to 0.3.
- The mean stress is handled by working in the maximum stress of the cycle (§4.2). The scatter band then has T ≈ 2.9.
- §4.3, eq. 5–6, the unifying design curve "valid for PS > 90 %", for PLA at 100 % infill: inverse slope k = 5.5, σ_max = 0.1 · σ_UTS at 2·10⁶ cycles.
- The authors' 2018 Procedia paper gives the same curve "for PS > 95 %".
- They name the effect of lower infill as open.

**How the check uses it** (`core/fdmcore/service.py`).
- The share of the one-off strength a part survives N times: f(N) = min(1, 0.1 · (2·10⁶ / N)^(1/5.5)).
  - 100 uses: 0.61
  - 1,000: 0.40
  - 10,000: 0.26
  - 100,000: 0.17
  - 2·10⁶: 0.10
- The FEA gives the peak stress under the full load, which is the maximum stress of a cycle that goes from no load to the load. So the target becomes max(2, 1/f(N)). The curve already covers the scatter (90 % survive), so it gets no extra margin, but the target never drops below the usual 2.
- "Used often" with no number means 10,000 uses (ten times a day for about three years). Shaking means 2·10⁶.

**Limits.**
- Measured on PLA. Other plastics use the same curve until tested; nylon and PETG tire less, so it errs safe for them.
- Lower infill is like built-in notches (the authors' own remark), so sparse parts can tire sooner than this says.
- Notches and inside corners: the corner factor (T-723) is elastic Kt; a fatigue Kf would be lower (q < 1), so this errs safe.
- Snap fits counted in strain, and living hinges, have their own rules (`research/sourced_A1_geometry_rules.yaml`).
