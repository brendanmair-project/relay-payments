export type ClockState = "idle" | "playing" | "paused" | "ended";

// The replay's clock: position in milliseconds of recorded time. Idle until the story is started, then it follows the
// wall clock (at `speed`) until it reaches the recording's duration. The wall clock is injected so tests control it.
export class ReplayClock {
  speed = 1;
  private mode: "idle" | "playing" | "paused" | "parked" = "idle";
  private anchorWall = 0;
  private anchorPos = 0;
  private duration = 0;

  constructor(private now: () => number = () => Date.now()) {}

  setDuration(ms: number): void {
    this.duration = ms;
  }

  get durationMs(): number {
    return this.duration;
  }

  position(): number {
    switch (this.mode) {
      case "idle":
        return 0;
      case "paused":
        return this.anchorPos;
      case "parked":
        return this.duration;
      default:
        return Math.min(this.duration, this.anchorPos + (this.now() - this.anchorWall) * this.speed);
    }
  }

  get state(): ClockState {
    if (this.mode === "parked") return "ended";
    if (this.mode === "playing" && this.position() >= this.duration) return "ended";
    return this.mode;
  }

  start(): void {
    this.anchorPos = 0;
    this.anchorWall = this.now();
    this.mode = "playing";
  }

  pause(): void {
    if (this.mode !== "playing") return;
    this.anchorPos = this.position();
    this.mode = "paused";
  }

  resume(): void {
    if (this.mode !== "paused") return;
    this.anchorWall = this.now();
    this.mode = "playing";
  }

  restart(): void {
    this.anchorPos = 0;
    this.mode = "idle";
  }

  // For a page opened directly (a payment or incident page): show the recording as it ended.
  parkAtEnd(): void {
    this.mode = "parked";
  }

  setSpeed(n: number): void {
    if (this.mode === "playing") {
      this.anchorPos = this.position();
      this.anchorWall = this.now();
    }
    this.speed = n;
  }
}
