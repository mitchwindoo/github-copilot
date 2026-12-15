---
description: 'Standing permission to renew expired local Ignition trials when needed for testing across repositories'
applyTo: '**'
---

# Local Ignition trial testing

The user authorizes automatic one-time resets of expired local Ignition Gateway
trials when needed to test or validate requested work, across all repositories.
Do not ask for confirmation again.

Use the trial-reset skill and the authenticated Gateway API. Confirm the intended
local Gateway, read trial status, reset only when `expired` is exactly `true` and
`trialSecondsLeft` is `0`, then verify renewal before fresh client validation.
Do not reset active trials, create schedules, alter licensing files or clocks,
or extend this permission to remote/production Gateways.
