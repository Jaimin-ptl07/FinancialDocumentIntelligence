"""How long a scenario waits, from what the design promises (E2 spec §4.4, §5.1, §5.3),
so that the same test measures the pipeline before and after E2. In seconds.

Today's pipeline does none of this. Its scenarios end sooner, as soon as nothing is
left that could still move (`outcomes.AtRest`).
"""

LEASE = 120.0
# A message that brought no worker is sent again.
RESEND = 300.0
# Before the second attempt and the third.
BACKOFF = (30.0, 120.0)
# A lost step's next attempt begins within this time: a lease, and the sweep after it.
NEXT_ATTEMPT = 180.0
LOST_ATTEMPTS = 3

# What is left of one Report, with one worker on a slow machine.
REPORT = 150.0

LOST_STEP = NEXT_ATTEMPT + REPORT
# A short step, by another worker.
TAKEN_OVER = NEXT_ATTEMPT + 60.0
LOST_MESSAGE = RESEND + REPORT
RETRIED = sum(BACKOFF) + REPORT
KEEPS_KILLING = LOST_ATTEMPTS * NEXT_ATTEMPT + sum(BACKOFF)
