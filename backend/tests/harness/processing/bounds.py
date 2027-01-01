"""How long a scenario waits, from what the design promises (E2 spec §4.4, §5.1, §5.3),
with the default settings. In seconds.

A cluster's steps have a shorter lease (`environment.STEP_LEASE_SECONDS`), which leaves
a slow machine room within these bounds. Every other interval is the default, so a
scenario cannot pass because something was sent or repaired sooner than in production.
A scenario whose Report can no longer move ends sooner (`outcomes.AtRest`).
"""

# A message that brought no worker is sent again.
RESEND = 300.0
# The longest waits before the second attempt and the third.
BACKOFF = (30.0, 120.0)
# A lost step's next attempt begins within this time: a lease, the sweep after it, and
# the first wait.
NEXT_ATTEMPT = 180.0
LOST_ATTEMPTS = 3

# What is left of one Report, with one worker on a slow machine.
REPORT = 150.0

LOST_STEP = NEXT_ATTEMPT + REPORT
# A short step, by another worker. RabbitMQ may hand the new attempt to the lost worker,
# which it believes alive until two or three heartbeats of 60 s are missing. It then gives
# the message to another one, within the same 180 s.
TAKEN_OVER = NEXT_ATTEMPT + 60.0
LOST_MESSAGE = RESEND + REPORT
RETRIED = sum(BACKOFF) + REPORT
KEEPS_KILLING = LOST_ATTEMPTS * NEXT_ATTEMPT + sum(BACKOFF)

# However long a service is away, a step that needs it has no more attempts than it takes
# to find that out.
OUTAGE_ATTEMPTS = 3
