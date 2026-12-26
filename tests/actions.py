"""Build explicit action preconditions from the view an owner would see."""


def expected(view):
    return dict(revision=view["revision"], state=view["state"])


def perform(jobs, key, action):
    return jobs.action(key, action, **expected(jobs.transcript(key)))
