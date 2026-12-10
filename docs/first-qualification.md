# First Dark Factory qualification

Start with the manually dispatched **Dark Factory sandbox qualification** workflow.
It needs no App or provider secrets, has no board access, and does not change the
runner's user namespace restriction. A pass proves only the runner's bubblewrap
namespace check. It does not prove that a worker is credential-isolated or that the
factory can work an issue.

Before authorizing a live worker:

1. Keep the provider key in a trusted broker and GitHub mutation credentials
   in the trusted orchestrator. Workers return patch and evidence data, not
   GitHub writes. Restrict the short-lived installation token to the named
   repositories. Scope broker access to the specific job and model operations.
2. Prove the boundary on a disposable runner with synthetic credentials. A
   worker must be able to edit its workspace but not read either credential or
   perform an out-of-scope GitHub operation. Prove the trusted parent can still
   perform the authorized operations. Clean up each job's state.
3. Provide the three named Actions secrets only to the approved caller, and
   grant the scoped App the required Projects permissions. Do not give workers
   a personal login or broaden App access to discover runners.
4. Pin the caller, keep polling off, then prove a dry run and one narrowly
   scoped test issue. Enable unattended continuation only after the acceptance
   checks in DevelopmentSuite issue 307 pass. Runner routing (DarkFactory
   issue 14) and unattended chaining (issue 15) are separate from sandbox proof.
