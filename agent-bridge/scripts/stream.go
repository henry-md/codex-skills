// Two JSON-lines endpoints on one trusted macOS/Linux account, locally or over ssh -T.
package main

import (
	"bufio"
	"crypto/rand"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"
)

var busy = errors.New("channel already in use")

func lock(path string, wait bool) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, err
	}
	op := syscall.LOCK_EX
	if !wait {
		op |= syscall.LOCK_NB
	}
	if err = syscall.Flock(int(f.Fd()), op); err != nil {
		f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, busy
		}
		return nil, err
	}
	return f, nil
}

func fifo(path string, mode int) (*os.File, error) {
	// Never block on open: a peer can quit during rendezvous.
	fd, err := syscall.Open(path, mode|syscall.O_NONBLOCK|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	if err = syscall.SetNonblock(fd, false); err != nil {
		syscall.Close(fd)
		return nil, err
	}
	return os.NewFile(uintptr(fd), path), nil
}

type link struct {
	slot, reader, guard, writer *os.File
	rx, tx                      string
}

func (l *link) unlink() { os.Remove(l.rx); os.Remove(l.tx) }

func (l *link) close() {
	// Release the slot last. The next pair must never see old readers/data.
	if l.writer != nil {
		l.writer.Close()
	}
	if l.reader != nil {
		l.reader.Close()
	}
	if l.guard != nil {
		l.guard.Close()
	}
	if l.slot != nil {
		l.slot.Close()
	}
}

func (l *link) reserve(base string) error {
	gate, err := lock(base+".gate", true)
	if err != nil {
		return err
	}
	defer gate.Close()
	left, err := lock(base+".left", false)
	if err != nil && !errors.Is(err, busy) {
		return err
	}
	right, err := lock(base+".right", false)
	if err != nil {
		if left != nil {
			left.Close()
		}
		return err
	}
	l.rx, l.tx = base+".in", base+".out"
	if left != nil {
		right.Close()
		l.slot = left
		l.unlink() // stale names after a crash; neither slot was occupied
		for _, path := range []string{l.rx, l.tx} {
			if err = syscall.Mkfifo(path, 0600); err != nil {
				return err
			}
		}
	} else {
		l.slot = right
		l.rx, l.tx = l.tx, l.rx
	}
	l.reader, err = fifo(l.rx, syscall.O_RDONLY)
	if err != nil {
		return err
	}
	// Hold off EOF while the other endpoint is starting.
	l.guard, err = fifo(l.rx, syscall.O_WRONLY)
	if err != nil {
		return err
	}
	if left == nil {
		l.writer, err = fifo(l.tx, syscall.O_WRONLY)
	}
	return err
}

type hello struct {
	Name string
	Half uint32
}

type frame struct {
	Text  *string `json:"text,omitempty"`
	Close bool    `json:"close,omitempty"`
}

type message struct {
	From string `json:"from"`
	Text string `json:"text"`
}

func handshake(l *link, in *bufio.Scanner, me string) (string, error) {
	var half [4]byte
	rand.Read(half[:])
	mine := hello{me, binary.BigEndian.Uint32(half[:])}
	if l.writer != nil {
		if err := json.NewEncoder(l.writer).Encode(mine); err != nil {
			return "", err
		}
	}
	var other hello
	if !in.Scan() || json.Unmarshal(in.Bytes(), &other) != nil || other.Name == "" {
		return "", errors.New("invalid peer hello")
	}
	if other.Name == me {
		// Let the other side fail promptly instead of waiting on its guard.
		if l.writer == nil {
			if w, err := fifo(l.tx, syscall.O_WRONLY); err == nil {
				json.NewEncoder(w).Encode(mine)
				w.Close()
			}
		}
		return "", errors.New("use different --from names")
	}
	if l.writer == nil {
		w, err := fifo(l.tx, syscall.O_WRONLY)
		if err != nil {
			return "", err
		}
		l.writer = w
		l.unlink() // from here on even a racing third client can't rejoin
		if err = json.NewEncoder(w).Encode(mine); err != nil {
			return "", err
		}
	}
	l.guard.Close()
	l.guard = nil
	h := mine.Half ^ other.Half
	words := strings.Fields("amber birch cedar dawn ember fjord grove harbor iris juniper kelp lilac maple nectar onyx pine")
	word := fmt.Sprintf("%s-%s-%06x", words[h>>28], words[(h>>24)&15], h&0xffffff)
	return other.Name, json.NewEncoder(os.Stdout).Encode(map[string]any{"verified": true, "peer": other.Name, "secret_word": word})
}

func send(out io.Writer) error {
	stdin := bufio.NewScanner(os.Stdin)
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	for stdin.Scan() {
		if len(stdin.Bytes()) == 0 {
			continue
		}
		var f frame
		if err := json.Unmarshal(stdin.Bytes(), &f); err != nil {
			return err
		}
		if f.Close {
			return nil
		}
		if f.Text == nil {
			return errors.New("expected a JSON text field")
		}
		if err := enc.Encode(frame{Text: f.Text}); err != nil {
			return err
		}
	}
	return stdin.Err()
}

func receive(in *bufio.Scanner, peer string) error {
	out := json.NewEncoder(os.Stdout)
	out.SetEscapeHTML(false)
	for in.Scan() {
		var f frame
		if err := json.Unmarshal(in.Bytes(), &f); err != nil {
			return err
		}
		if f.Text == nil {
			return errors.New("invalid peer frame")
		}
		if err := out.Encode(message{peer, *f.Text}); err != nil {
			return err
		}
	}
	if err := in.Err(); err != nil {
		return err
	}
	return out.Encode(map[string]bool{"disconnected": true})
}

func run() error {
	me := flag.String("from", "", "session id")
	timeout := flag.Duration("timeout", 120*time.Second, "time allowed to pair")
	flag.Parse()
	channel := flag.Arg(0)
	if flag.NArg() != 1 || len(channel) == 0 || len(channel) > 64 || strings.Trim(channel, "0123456789") != "" || *timeout <= 0 {
		return errors.New("usage: bridge [--from NAME] [--timeout 120s] NUMBER")
	}
	if *me == "" {
		*me = os.Getenv("CLAUDE_CODE_SESSION_ID")
	}
	if *me == "" {
		*me = os.Getenv("CODEX_THREAD_ID")
	}
	if *me == "" {
		*me = rand.Text()
	}
	if len(*me) > 160 || !utf8.ValidString(*me) || strings.IndexFunc(*me, unicode.IsControl) >= 0 {
		return errors.New("invalid session name")
	}
	dir := os.Getenv("AGENT_BRIDGE_DIR")
	if dir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return err
		}
		dir = filepath.Join(home, ".agent-bridge", "streams")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return err
	}
	if !info.IsDir() || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return errors.New("use a private directory owned by this account (mode 0700)")
	}
	// Opening a FIFO can race a dead peer. Timeout also bounds a partial hello.
	timer := time.AfterFunc(*timeout, func() {
		fmt.Fprintln(os.Stderr, "no peer joined before the timeout")
		os.Exit(1)
	})
	defer timer.Stop()
	var l link
	defer l.close()
	if err = l.reserve(filepath.Join(dir, channel)); err != nil {
		return err
	}
	in := bufio.NewScanner(l.reader)
	in.Buffer(nil, 256*1024) // allow JSON escaping of the 64 KiB stdin frame
	peer, err := handshake(&l, in, *me)
	if err != nil {
		return err
	}
	timer.Stop()
	done := make(chan error, 2)
	go func() { done <- send(l.writer) }()
	go func() { done <- receive(in, peer) }()
	return <-done
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
