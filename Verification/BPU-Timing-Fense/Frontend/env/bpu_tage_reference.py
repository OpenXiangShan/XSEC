"""Small independent models of TAGE counters and reset progress.

Expected values come from documented counter/arbitration rules and topology,
not from reading the DUT's newly computed result.
"""
from dataclasses import dataclass


def saturating_update(value, taken, width):
    maximum = (1 << width) - 1
    assert 0 <= value <= maximum
    return min(maximum, value + 1) if taken else max(0, value - 1)


def positive(value, width):
    return value >= (1 << (width - 1))


def weak(value, width):
    midpoint = 1 << (width - 1)
    return value in (midpoint - 1, midpoint)


def useful_update(counter, useful, actual, alternate, counter_width, useful_width):
    increment = positive(counter, counter_width) == bool(actual) and bool(actual) != bool(alternate)
    return min((1 << useful_width) - 1, useful + int(increment))


def provider_choice(hits, counters, use_alt, width):
    """Longest-history provider and next-longest alternate; encoded direction."""
    ordered = sorted(hits, reverse=True)
    if not ordered:
        return None, None, False
    provider = ordered[0]
    alternate = ordered[1] if len(ordered) > 1 else None
    use_provider = not use_alt or not weak(counters[provider], width)
    return provider, alternate, use_provider


def allocation_ways(valid, counters, useful, counter_width):
    """Allocation prefers invalid ways, then weak unused ways, then unused ways."""
    invalid = [i for i, value in enumerate(valid) if not value]
    weak_unused = [i for i, value in enumerate(counters) if weak(value, counter_width) and useful[i] == 0]
    unused = [i for i, value in enumerate(useful) if value == 0]
    return invalid or weak_unused or unused


@dataclass
class UsefulScan:
    sets: int
    index: int = 0
    active: bool = False

    def edge(self, *, start, write_fire):
        if start:
            self.active, self.index = True, 0
        elif self.active and write_fire:
            if self.index == self.sets - 1:
                self.active, self.index = False, 0
            else:
                self.index += 1
        return self.active, self.index


def reset_done_offset(entry_rows, useful_sets):
    # T only starts the transaction; N writes occur on T+1 ... T+N.
    # Completion is high at the pre-edge sample of T+N+1.
    return max(entry_rows, useful_sets) + 1
