# Contributing

Thanks for contributing to AerialViews+.

## Workflow

1. Fork the repository
2. Create a feature or fix branch
3. Make your changes
4. Open a pull request against this fork

## Notes For This Fork

- This project is a GPL-licensed fork of `theothernt/AerialViews`
- Developed with AI coding assistance under maintainer direction
- Please keep changes focused and clearly describe user-visible behavior changes in the pull request

## NewPipe Fixes

If YouTube extraction breaks after a YouTube site change, the first place to check is the NewPipe Extractor version in:

```text
gradle/libs.versions.toml
```

In many cases, the fix is a version bump of the `newpipeextractor` dependency plus any required compatibility adjustments.

## Bug Reports

Always include:

- Device model
- Android version
- App version
- Whether the issue happens in YouTube-only playback, mixed playback, or non-YouTube sources
- A short sanitized error excerpt only if useful; never post raw logs, private URLs, credentials, account details, network names or device identifiers

## Pull Requests

- Keep one logical change per pull request when possible
- Do not remove upstream attribution
- Do not replace the project license with a different license
