# IP, authorship, and provenance — Version 1.00

## Product and recorded human direction

Project: Rain Pass Sky Green. Product: TYN Power Controller. Home Assistant
App slug: `tyn`.

The developer’s recorded product direction is to automate electricity buying and selling
while keeping ordinary household load and owner-planned EV/AC use configurable.
The product distinction between Vo (physical volume) and Va (value-based
selection), the observe-only default, safety and ownership gates, and the
requirement for an explicit single-writer handover are part of that
requirements and architecture record.

The source history records earlier user automation being ported into the TYN
project. Before release, maintain an attribution record for the specific
originating automations and confirm their rights-holder and permission.
Parity documentation is useful technical lineage evidence; it does not by
itself prove authorship or ownership.

AI tools assisted implementation and documentation under human direction.
The release record contains human requirements, architecture decisions,
validation and review evidence, but not a complete file-by-file authorship
ledger. Do not claim every line is wholly human-authored, automatically
copyrightable, or guaranteed non-infringing. Retain available prompts,
decisions, revisions, code reviews and test evidence to distinguish human
selection and modification from generated suggestions.

## Licence and third-party materials

The release licence is GNU GPL version 3 (GPL-3.0-only).
Copyright (C) 2026-2027 Rain Pass Sky Green developer. The licence printed in the repository applies only to material for which the relevant copyright holder can grant rights. It does not relicense websockets, Home Assistant, Supervisor or upstream integrations. Preserve the BSD-3-Clause websockets notice. For the original source and dependencies, see [THIRD_PARTY_INVENTORY.md](THIRD_PARTY_INVENTORY.md).

## Compatibility and warranty statement

The documented known setup is the original developer’s HA installation using Sigenergy data
through `sigenergy2mqtt`, Amber Express, and Solcast. The package’s bindings
assume the documented roles and units, AUD/kWh price inputs, and
Australia/Sydney boundaries for the dated profile seed. This does not create a
general compatibility claim for different hardware, firmware, phase
configuration, region, retailer plan, or integration versions.

An earlier candidate was observed installed and armed with confirmed Vo/Va and executor decisions on the original installation. Version 1.00 has independent targeted offline evidence; it has not yet been commissioned. These kinds of evidence are distinct and do not establish broad compatibility.

Use observe-only first, validate entity freshness and device readbacks, back up
HA, and maintain exactly one writer. Arm only after a human-approved handover.
The software is provided without a promise of fitness for a particular
installation, safe physical response, cost savings, or continuous operation.
Any warranty disclaimer or limitation applies only to the extent permitted by
law and does not remove rights that cannot legally be excluded.

## Third-party and naming boundaries

The RC4 source archive contains no identified bundled logo or other visual
asset and its source inventory reports no vendored third-party code. Check
every later-added asset and copied source again before release. External HA
integrations and services remain independently licensed and operated by their
owners. No trademark clearance, patent rights, or ownership of external
integrations is claimed.

TYN derives from Cantonese *tai yeung nang* (太陽能), meaning solar energy. Rain Pass Sky Green takes its name heritage from 雨過天青, the sky clearing after rain. The product name is TYN Power Controller. This heritage note does not assert
trademark rights.
