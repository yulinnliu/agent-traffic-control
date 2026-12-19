# Contributing

Agent Traffic Control is maintained by one Owner for their own use and
published so others can take what fits ([`SCOPE.md`](SCOPE.md)). Reports and
changes from outside are welcome within that scope. This page says what to
send and what happens to it.

## Ask, report or propose

- A question, or an idea for something ATC does not do: open a
  [Discussion](https://github.com/yulinnliu/agent-traffic-control/discussions).
- A failure you observed in a real session: open an
  [issue](https://github.com/yulinnliu/agent-traffic-control/issues/new/choose).
  [`SCOPE.md` § The bar for an issue](SCOPE.md#the-bar-for-an-issue) says
  which issues stay open.
- A security problem: report it privately through
  [GitHub's advisory form](https://github.com/yulinnliu/agent-traffic-control/security/advisories/new).

## Send a change

1. **Start from an issue the Owner labelled `accepted`.** A typo, a broken
   link or a wrong statement in a document needs none. Any other pull request
   without an accepted issue is closed with a pointer here: every change is a
   task the Owner opens, and the Owner decides that first.
2. **Fork, branch from `main` and keep the branch linear**: rebased onto
   `main`, without merge commits, one commit per reviewable change, with a
   subject in the form `fix(scope): what changes`.
3. **Run the checks**, with git and [uv](https://docs.astral.sh/uv/)
   installed, from the repository root:

   ```sh
   uv run --locked --project adapters/python pre-commit run --all-files
   uv run --locked --project adapters/python pytest adapters/python/tests/test_<area>.py
   ```

   A change to behaviour comes with a test that fails without it.
   [`adapters/python/README.md` § Selected tests](adapters/python/README.md#selected-tests)
   says which tests a change affects.
4. **Open the pull request** against `main` and fill in its template.

## What happens to a pull request

`main` moves only through the Owner's `atc integrate`, so a pull request is
never merged with GitHub's button. It enters the flow every change takes
([`docs/WORKFLOW.md` § A pull request from outside](docs/WORKFLOW.md#a-pull-request-from-outside)):

1. The Owner reads it, and declines it with the reason or opens a task for
   it.
2. A writer session brings your commits onto the task's branch with you as
   their author, and adds commits of its own for what the review asks. You
   may be asked to change the pull request first.
3. A reviewer session checks one exact commit; the Owner integrates it and
   pushes `main`.
4. The pull request shows as merged when your commits reached `main`
   unchanged. When they were rebased or amended on the way, the Owner closes
   it with a comment naming the commit on `main`; that commit carries your
   name.

You need no `atc` install for any of this.

## Licence

The project is under the [MIT License](LICENSE). By opening a pull request
you agree that your contribution is licensed under it. You answer for what
you send, whichever tool wrote it.
