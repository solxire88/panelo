# packages

Shared libraries used by the apps: `pipeline_common` (config model, loader, database helper) and `privacy` (the age and
consent gate, pseudonyms, erasure). They run nothing by themselves and never import from `apps/`.
