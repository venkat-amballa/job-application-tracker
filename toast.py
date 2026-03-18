from win11toast import notify


def show_test_toast() -> None:
    notify(
        title="Hello",
        body="This is a Windows notification from Python",
        duration="short",
    )


if __name__ == "__main__":
    show_test_toast()
