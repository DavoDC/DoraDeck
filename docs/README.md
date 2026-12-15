# DoraDeck docs

Public-safe notes about the Dreame L40 Plus robot vacuum and the tools that talk to it. Nothing in these files is official manufacturer documentation, and each note says which facts were observed, verified from the manual, or still unknown.

## Index

- [Setup.md](Setup.md): full first-time setup, from Home Assistant and the Tasshack integration to a working DoraDeck.
- [Usage.md](Usage.md): the command line, the editor launcher, the tabs, reminders and the safety details.
- [ScheduleFormat.md](ScheduleFormat.md): the on-robot schedule string, its fields, and the observed room option encoding.
- [HomeAssistantIntegration.md](HomeAssistantIntegration.md): running the robot through Home Assistant with the Tasshack integration, card licences, security notes, and Docker and remote-access guidance.
- [RobotFacts.md](RobotFacts.md): facts from the manufacturer manual (2.4 GHz only, no Ethernet, buttons, warranty terms) restated in our own words.
- [NetworkIsolation.md](NetworkIsolation.md): the general approach to giving a 2.4 GHz-only robot its own Wi-Fi without changing the main network.
- [ValetudoStatus.md](ValetudoStatus.md): whether the replacement firmware Valetudo supports this model, and the decision rule.
- [AreaPlanner.md](AreaPlanner.md): how the weekly plan is balanced from room areas measured on the robot map.
- [DESIGN.md](DESIGN.md): the editor design rules, layout, type, colour and the safety order for buttons that touch the robot.
- [RelatedProjects.md](RelatedProjects.md): GitHub projects, cards and add-ons related to Dreame robots.

## Reminders

The `reminders` list in `config/config.json` drives the read-only reminders on the week view. Keys: `id`, `name`, `every_days` (1 to 365), `days` (`Mon` to `Sun`), `pick` (`lightest` or `first`), `last_done` (`YYYY-MM-DD` or empty), `steps` (tooltip, 300 characters). The server reads the file on each `/api/state` request and returns only the cleaned list under `reminders`, never any other config key. The reminder is shown on the week view as a summary line, plus a badge on its weekday when the next date is within 7 days or it is due. Full details are in the README.

## Rules for these docs

- Write generic wording. Do not include personal names, workspace paths, house layout, room names, purchase details, tokens, IP addresses or screenshots of a personal map.
- Mark each fact as observed, verified, unverified or not found.
- Do not copy manufacturer manual text. Restate the facts.
