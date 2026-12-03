from copy import deepcopy

from sqlalchemy import select

from backend.app.db import DraftCheckpoint, Job
from backend.app.domain import Problem
from backend.app.intake import digest


def disclosure_plan(payload):
    blocks = [{"section": section["name"], "block_id": item["id"],
               "fact_ids": item["fact_ids"], "content_hash": digest(item)}
              for section in payload["sections"] for item in section["blocks"]]
    expected = [{"object_id": key, "kind": fact["kind"], "object_hash": digest(fact),
                 "block_ids": [item["block_id"] for item in blocks if key in item["fact_ids"]]}
                for key, fact in payload["fact_map"].items()]
    expected.extend({"object_id": claim["id"], "kind": "claim", "object_hash": digest(claim),
                     "dependency_ids": claim["dependency_ids"], "block_ids": [claim["id"]]}
                    for claim in payload["claims"])
    return {"schema_version": 2, "blocks": blocks, "expected_objects": expected,
            "numbering_map": payload["numbering_map"],
            "fact_hash": digest(payload["fact_map"]), "claims_hash": digest(payload["claims"])}


class CheckpointStore:
    def __init__(self, worker, attempt):
        self.worker, self.attempt = worker, attempt

    def artifact(self, key, context, generate):
        if not self.worker.renew(self.attempt):
            raise Problem("DRAFT_LEASE_LOST", "Worker lease is no longer active", 503)
        context_hash = digest({"config": self.attempt.config, "context": context})
        with self.worker.sessions.begin() as db:
            job = db.scalar(select(Job).where(*self.worker.active(self.attempt)).with_for_update())
            if job is None:
                raise Problem("DRAFT_LEASE_LOST", "Worker lease is no longer active", 503)
            row = db.get(DraftCheckpoint, (self.attempt.job_id, key))
            if row is not None and row.context_hash == context_hash:
                if digest(row.payload) != row.output_hash:
                    raise Problem("CHECKPOINT_CORRUPT", "Checkpoint checksum mismatch", 409)
                return deepcopy(row.payload)
        output = generate()
        with self.worker.sessions.begin() as db:
            job = db.scalar(select(Job).where(*self.worker.active(self.attempt)).with_for_update())
            if job is None:
                raise Problem("DRAFT_LEASE_LOST", "Worker lease is no longer active", 503)
            row = db.get(DraftCheckpoint, (self.attempt.job_id, key))
            if row is None:
                db.add(DraftCheckpoint(project_id=self.attempt.project_id, run_id=self.attempt.job_id,
                                       block_id=key, context_hash=context_hash,
                                       output_hash=digest(output), payload=output))
            elif row.context_hash != context_hash or row.output_hash != digest(output):
                raise Problem("CHECKPOINT_CONTEXT_CHANGED", "Queue a new version for changed inputs", 409)
        return output

    def translation(self, key, context, generate):
        """Reuse verified text across document runs within the same project."""
        if not key.startswith('english:'):
            return self.artifact(key, context, generate)
        from backend.app.patent_english import checked_translation
        def reusable():
            with self.worker.sessions() as db:
                candidates = db.execute(select(DraftCheckpoint, Job.config).join(
                    Job, Job.id == DraftCheckpoint.run_id).where(
                    DraftCheckpoint.project_id == self.attempt.project_id,
                    Job.project_id == self.attempt.project_id,
                    DraftCheckpoint.block_id == key,
                    DraftCheckpoint.run_id != self.attempt.job_id,
                ).order_by(Job.created_at.desc()))
                for row, config in candidates:
                    if (row.context_hash != digest({'config': config, 'context': context})
                            or row.output_hash != digest(row.payload)
                            or row.payload.get('source') != context['source']
                            or row.payload.get('provider') != context['provider']):
                        continue
                    try:
                        checked_translation(context['source'], row.payload.get('english'))
                    except Problem:
                        continue
                    return deepcopy(row.payload)
            return generate()
        return self.artifact(key, context, reusable)

    def materialize(self, payload):
        blocks = [{"section": section["name"], "block_id": item["id"],
                   "fact_ids": item["fact_ids"], "content_hash": digest(item)}
                  for section in payload["sections"] for item in section["blocks"]]
        if len({item["block_id"] for item in blocks}) != len(blocks):
            raise Problem("DUPLICATE_PLAN_BLOCK", "Block identifiers must be unique", 409)
        plan = disclosure_plan(payload)
        self.artifact("$plan", plan, lambda: plan)
        for section in payload["sections"]:
            for index, item in enumerate(section["blocks"]):
                section["blocks"][index] = self.artifact("block:" + item["id"],
                                                        {"plan_hash": digest(plan), "block": item},
                                                        lambda item=item: item)
        payload["disclosure_plan"] = plan
        return payload
