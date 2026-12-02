from client.app.operations import Operations


def test_mutation_rejects_repeat_navigation_and_close_until_finished():
    operations = Operations()
    ticket = operations.begin(exclusive=True)
    assert ticket
    assert operations.begin(exclusive=True) is None
    assert operations.begin() is None
    assert not operations.navigate()
    assert not operations.close()
    assert operations.complete(ticket)
    assert not operations.complete(ticket)
    assert operations.navigate() and operations.close()
    assert operations.begin() is None


def test_navigation_or_close_drops_late_read_results():
    operations = Operations()
    first = operations.begin()
    assert operations.navigate()
    assert not operations.complete(first)
    second = operations.begin()
    assert operations.close()
    assert not operations.complete(second)


def test_starting_mutation_invalidates_prior_reads():
    operations = Operations()
    read = operations.begin()
    mutation = operations.begin(exclusive=True)
    assert not operations.complete(read)
    assert operations.complete(mutation)
