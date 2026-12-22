"""Stand-ins for the services that the toolkit talks to. The SMTP server is a real one, on this machine."""

import socket
import threading
import time


class SmtpServer:
    """Keeps the emails it gets in .received: (sender, [recipients], text).

    answers changes what it says to a command, by its beginning: {"RCPT TO:<bad@": "550 No such user"}. The answer
    None is hanging up without a word. "." is the answer to the text of an email, which takes `slow` seconds.
    """

    def __init__(self, answers=None, slow=0):
        self.answers, self.slow = answers or {}, slow
        self.received, self.commands = [], []
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)  # on Linux, what wakes up the accept() of the other thread
        except OSError:
            pass
        self.socket.close()

    def _serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            with connection, connection.makefile("rwb") as stream:
                try:
                    self._talk(stream)
                except OSError:
                    pass

    def _talk(self, stream):
        def say(answer):
            stream.write(answer.encode() + b"\r\n")
            stream.flush()

        sender, to = None, []
        say("220 test")
        for line in stream:
            command = line.decode().strip()
            self.commands.append(command)
            answer = self._answer(command, "250-test\r\n250 AUTH PLAIN" if command.startswith("ehlo") else "250 OK")
            if answer is None:
                return
            if command.startswith("mail") and answer[0] == "2":
                sender, to = command.split("<")[1].split(">")[0], []
            elif command.startswith("rcpt") and answer[0] == "2":
                to.append(command.split("<")[1].split(">")[0])
            elif command.startswith("AUTH") and answer == "250 OK":
                answer = "235 Welcome"
            elif command == "data" and answer == "250 OK":
                say("354 Go on")
                text = []
                for line in stream:
                    if line == b".\r\n":
                        break
                    text.append(line[1:] if line.startswith(b"..") else line)
                time.sleep(self.slow)
                answer = self._answer(".", "250 Taken")
                if answer is None:
                    return
                if answer[0] == "2":
                    self.received.append((sender, to, b"".join(text)))
            say(answer)
            if command == "quit":
                return

    def _answer(self, command, usual):
        return next((answer for start, answer in self.answers.items() if command.lower().startswith(start.lower())),
                    usual)


class Telegram:
    def __init__(self):
        self.sent = []

    def send_long(self, chat_id, text, **extra):
        self.sent.append(text)

    def call(self, method, params=None):
        return {"username": "test_bot"}
