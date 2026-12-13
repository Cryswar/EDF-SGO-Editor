# Releasing a beta

Use this checkout for release work. Keep game files, personal labels, private tools and logs out of commits.

1. Update VERSION in launcher.py and run python -B test_editor.py. On machines without EDF, the two game integration tests skip. Run them locally with both stock games available before releasing.
2. Commit and push main. Check the Actions tab for the three platform tests and the Windows packaging job.
3. Push a new tag matching VERSION with a leading v, for example v1.0.0-rc3. Use a fresh version for every beta.
4. The workflow checks the packaged executable and checksums, then prepares a draft prerelease. Review the notes and assets, test the Windows ZIP, and publish from Releases when ready.

The Actions artifact contains both ZIPs and their checksums for 14 days. Published release assets stay attached to their release. For a manual build, follow the README.
