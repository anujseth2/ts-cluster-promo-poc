"""metadata/search as the cluster answers it, for walk tests: `identifier` matches a GUID or a
name (first match wins for a name), `obj_identifier` matches an obj_id (verified on-cluster)."""


def search(objects, body):
    """objects: {GUID: (name, obj_id, subtype)}."""
    out = []
    for m in body["metadata"]:
        if "obj_identifier" in m:
            hits = [g for g, o in objects.items() if o[1] == m["obj_identifier"]]
        else:
            ident = m.get("identifier")
            hits = [ident] if ident in objects else [g for g, o in objects.items() if o[0] == ident]
        out += [{"metadata_id": g, "metadata_name": objects[g][0], "metadata_obj_id": objects[g][1],
                 "metadata_header": {"type": objects[g][2]}} for g in hits]
    return out
