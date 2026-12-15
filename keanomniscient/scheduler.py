"""Serial scheduling. Deadlines use the monotonic clock, not catalog timestamps."""

INTERVALS = {"sweep": (1800, 300), "pulse": (300, 60), "watch": (120, 60)}


def run_channels(channels, *, clock, wait, check_cooldown, emit, on_schedule=None, cancel=None):
    """Run the earliest due channel. None marks an in-flight round in UI snapshots."""
    started = clock()
    due = {name: started + stagger for name, _, stagger, _ in channels}

    def publish():
        if on_schedule is not None:
            on_schedule(due.copy())

    publish()
    while True:
        if cancel is not None:
            cancel(0)  # Cooperative cancellation before starting another round.
        check_cooldown()
        name, interval, _, run = min(channels, key=lambda channel: due[channel[0]])
        remaining = due[name] - clock()
        if remaining > 0:
            wait(min(remaining, 5))
            continue
        due[name] = None
        publish()
        _, delay = run()
        due[name] = clock() + max(interval, delay)
        publish()
        emit(f"  next {name} in {due[name] - clock():.0f}s")
