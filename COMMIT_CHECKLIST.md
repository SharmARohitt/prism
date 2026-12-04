# Commit Message Checklist

Use this before every `git commit` to ensure professional, clear messages.

## Subject Line (First 72 characters)

- [ ] **Starts with type**: feat, fix, perf, test, docs, refactor, chore, ci, build, style
- [ ] **Includes scope**: (graph), (api), (models), (frontend), (worker), etc.
- [ ] **Imperative mood**: "add" not "added", "fix" not "fixed"
- [ ] **Present tense**: "implement" not "implemented"
- [ ] **Descriptive**: Reader understands what was accomplished
- [ ] **No period at end**: "feat(graph): add unused code detection" ✓
- [ ] **Under 72 characters**: Will fit in git log --oneline

**Examples:**
- ✅ `feat(graph): deterministic unused code analysis`
- ✅ `fix(worker): prevent job lease exhaustion on restart`
- ✅ `perf(query): reduce graph load from 12s to 3.5s`
- ❌ `This works behind the scenes — it implements the application's core behavior`
- ❌ `fixed the bug in the api`

---

## Body (For substantial changes)

- [ ] **Blank line after subject**: Separates heading from body
- [ ] **Explains the PROBLEM**: Why this change was needed
- [ ] **Explains the SOLUTION**: Approach and key decisions (not code walkthrough)
- [ ] **States the IMPACT**: What users/developers experience
- [ ] **Describes TESTING**: How to validate; test results
- [ ] **Acknowledges TRADEOFFS**: Performance vs. memory, complexity vs. robustness
- [ ] **Uses markdown headers**: ## Problem, ## Solution, ## Impact, ## Testing
- [ ] **Line wrapping**: 60-80 characters per line (readable in terminal)
- [ ] **Active voice**: "added caching" not "caching was added"
- [ ] **Specific numbers**: "2.3x faster", "5% reduction", "25 tests"

**Structure:**
```
## Problem
Why this change exists / what pain point it addresses

## Solution
Approach taken; key decisions; components involved

## Impact
What users experience; performance changes; compatibility notes

## Testing
How to verify; test results; rollback strategy (if needed)
```

---

## References

- [ ] **Issue links included**: "Fixes #123" or "Related to #456"
- [ ] **Multiple issues if applicable**: "Fixes #287, Related to #145"
- [ ] **Clear reference style**: Use "Fixes" (GitHub auto-closes), "Related to", "Closes"

---

## Code Quality

- [ ] **All tests passing**: Run full test suite before committing
- [ ] **Build succeeds**: Frontend/backend compile/build clean
- [ ] **No debugging code**: Remove console.log, print statements, TODOs
- [ ] **Code reviewed**: (if applicable for your team)

---

## Examples: Quick Templates

### Feature

```
feat(<scope>): <action> <what>

## Problem
[Why this was needed]

## Solution
[Approach and key decisions]

## Impact
[What users/developers experience]

## Testing
[How to validate]

Fixes #123
Related to #456
```

### Bug Fix

```
fix(<scope>): <description>

## Problem
[Description of bug and impact]

## Root Cause
[Why it happened]

## Solution
[What was changed]

## Impact
[What's fixed; backward compatibility]

## Testing
[Verification steps]

Fixes #123
```

### Performance

```
perf(<scope>): <improvement description> (Nx faster)

## Problem
[Performance issue; current metrics]

## Root Cause
[Why it's slow]

## Solution
[Optimization approach]

## Impact
[Before/after metrics; tradeoffs]

## Testing
[Benchmark results]

Related to #123
```

### Refactor

```
refactor(<scope>): <what was refactored>

## Motivation
[Why refactor now]

## Changes
[What was changed; breaking changes?]

## Impact
[Code clarity, maintenance, performance]

## Testing
[Test coverage; no regression]

Closes #123
```

---

## Common Mistakes to Avoid

❌ **Generic subject**: "fixed stuff", "updated code", "this works"  
✅ **Specific subject**: "fix(api): handle null references in graph queries"

❌ **No context**: "Added tests"  
✅ **Clear context**: "test(graph): add 25 tests for reachability analysis"

❌ **Code walkthrough**: "Changed function X to call Y instead of Z"  
✅ **Decision rationale**: "Refactored to use batch queries instead of N+1; reduces latency by 60%"

❌ **No issue links**: Orphaned commits hard to trace  
✅ **Clear references**: "Fixes #287 (architecture intelligence backlog)"

❌ **Multiple unrelated changes**: "Fixed bug + added feature + refactored models"  
✅ **Single logical unit**: One commit per concern (use `git add <file>` to stage selectively)

---

## Pro Tips

1. **Commit small, commit often**
   - Each commit = one logical unit
   - Easier to revert, easier to understand
   - Better `git blame` and `git bisect` results

2. **Write for the future reader**
   - Will you remember this in 6 months?
   - Will a new team member understand it?
   - Would a commit message replace a code comment?

3. **Use scope consistently**
   - graph, api, models, frontend, worker, indexer, auth, etc.
   - Reviewers can filter: `git log --grep="graph"` or `git log --oneline | grep graph`

4. **Link to issues**
   - Provides business context
   - Helps trace feature requests back to implementation
   - GitHub/GitLab auto-link these

5. **Be honest about tradeoffs**
   - "Performance: +2s startup for 10x faster queries"
   - "Backward compat: view aliases provided; 2-week deprecation window"
   - Build trust with your team

---

## Useful Git Commands

```bash
# See recent good commits
git log --oneline -20

# Format: show subject + body for a commit
git log -1 --format=%B

# See commits by scope
git log --oneline --grep="graph"

# Amend last commit (before push)
git commit --amend --no-edit

# Interactive rebase to fix commit messages (before push)
git rebase -i HEAD~5

# Set up template globally
git config --global commit.template ~/.git-commit-template

# Set up template per repo
git config commit.template .gitmessage
```

---

## Final Check

Before hitting `git push`:

✅ Subject line clear and specific  
✅ Body explains why, not just what  
✅ Impact and testing documented  
✅ Issue references included  
✅ All tests passing  
✅ Build succeeds  
✅ Not mixing unrelated changes  
✅ Ready to be read by others  

**You're good to go!**
