"""Reading documents: vision transcription, structured extraction, grounding, write-back.

PIPELINE_VERSION is bumped when the reading pipeline changes enough that existing documents
should be re-read; sync re-queues every document whose enrich_version is lower.
"""

PIPELINE_VERSION = 1
