# VPS deploy readiness

Objective: leave every repository ready so that, once a VPS exists, only configuration and deployment remain.
Delivery: pull requests per repository; merge only what passes tests and CI. No deployment may run.
Test runner: `./gradlew test` per service, plus GitHub Actions checks.

## Specs

- S1: Disable the deploy workflows that are still active (payments-service, products-service, discovery-server).
- S2: Create the missing pull requests and run tests and CI on all of them.
- S3: Merge only the ones that pass, then update the submodule pointers in the root repository.
- S4: Write a VPS guide with secrets, environment variables, database migrations and deployment order.
- S5: Exclude old branches and automated PRs (Dependabot, Qodana, the old root pointer PR).

## Tasks

- T1 (S1) inline: disable deploy workflows. Status: done (all six report `disabled_manually`)
- T2 (S2, S5) inline: pull requests, tests, CI. Status: done; CI fails on the dependency scan
- T3 (S3) inline: merge and update pointers. Status: cancelled by L4; pull requests stay open, root pointers updated
- T4 (S4) inline: VPS guide. Status: done (`docs/deployment/vps-setup.md`)

## Log

- L1 (2026-11-30): "deja los repositorios listo para configurarlos cuando tengamos la vps para desplegar todas las nuevas funcionalidades"
- L2 (2026-11-30): "sí, avanzá con los cuatro pasos, incluido el merge"
- L3 (2026-11-30): "sí, actualizá las dependencias y mergeá lo que pase el CI"
- L4 (2026-11-30): "deja todo con un pr abierto para que cuando tenga la vps hago el backup de lo que tengo en produccion que ya lo tengo en un zip luego configuro la vps en cada repositorio y con un pr mergeo y se despliega todo lo nuevo sin tanta cosa"
- L4 supersedes S3 merge: nothing is merged. clients-service#111 added so every service has a pull request.
