// Seeded random numbers for the in-browser model (REL-78). Mulberry32: a small, well-known 32-bit generator. The
// numbers depend only on the seed, so a run repeats exactly (the simulator's own draws are SHA-256 hashes of the payment
// reference, simulator/processors/outcomes.py; this model draws in a fixed order from one stream instead).
export function mulberry32(seed: number): () => number {
  let a = seed | 0;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
