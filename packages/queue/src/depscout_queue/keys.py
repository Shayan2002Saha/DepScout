"""What the server's runner and the workers agree on: DepScout's own Redis keys, and how long
things wait. (arq's keys start with ``arq:``; the Redis ACL allows DepScout only these two
prefixes.)"""

from datetime import timedelta

# DepScout's job record: task, owner, version stamp, creation time.
RECORD_PREFIX = "depscout:job:"
# Set by a worker when it starts a job, so the runner can tell "never started" from "started,
# then abandoned" even after arq has cleared its own bookkeeping.
STARTED_PREFIX = "depscout:started:"
# Rate-limit counters, one per user, limit and window (DS-42).
LIMITS_PREFIX = "depscout:limits:"
# The set of a user's unfinished jobs, for the cap on how many each user may have (DS-42).
ACTIVE_PREFIX = "depscout:active:"
# A record must outlive the job's result, or even its owner would be told "no job with this ID"
# while the result still exists. The longest a job can take to end is three queue waits (its
# first pickup, and after each of two crashed workers), two lapsed claims, and the refusal of a
# third try; then its result is kept for an hour: 3 x 15 min + 2 x 10 min 40 s + 1 h = 2 h 06 min.
# Three hours covers that with room to spare; a test recomputes it from the actual limits.
RECORD_TTL = timedelta(hours=3)
# How long a job may wait in the queue: for its first pickup, and again after its worker died.
# Well above the longest run (10 minutes), so a merely busy queue doesn't trip it.
QUEUE_LIMIT = timedelta(minutes=15)

# Assessment runs (Phase 3, DS-59): their own arq queue, separate from the tool jobs' default one,
# so agent workers take runs and tool workers take tool jobs. The message carries only the run's
# ID (its row in Postgres holds everything else); the arq job ID is the run's ID, so a run can't be
# queued twice.
PIPELINE_QUEUE = "arq:pipeline"
PIPELINE_TASK = "assessment_run"
# Test connection for a user's model setting (DS-85), on the same queue: only agent workers can
# open the key. The message carries only the setting's ID; the arq job ID is "probe:" + that ID,
# so a setting is tested once at a time.
PROBE_TASK = "probe_config"
PROBE_JOB_PREFIX = "probe:"
