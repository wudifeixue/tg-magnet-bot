import json

from app import sender

MB = 1 << 20
FILM = ("film.mkv", 900 * MB)


def plan(*files, junk=()):
    listed = [[n, s, 1] for n, s in files] + [[n, s, 0] for n, s in junk]
    return [(how, len(names)) for how, names in sender.plan({"files": json.dumps(listed)})]


def many(n, name, size=2000):
    return [(name.format(k), size) for k in range(n)]


def test_extras_of_a_video():
    assert plan(FILM, *many(3, "{}.srt")) == [("video", 1)] + [("file", 1)] * 3  # 3 个以内逐个发
    assert plan(FILM, *many(9, "Subs/{}.srt")) == [("video", 1), ("zip", 9)]     # 多了就打成一个包，跟在视频后面
    assert plan(FILM, *many(3, "{}.srt"), junk=many(5, "{}.txt")) == [("video", 1)] + [("file", 1)] * 3  # 不发的不算数
    assert plan(FILM, FILM, *many(2, "{}.ass"), *many(2, "{}.pdf")) == [("video", 1)] * 2 + [("zip", 4)]


def test_other_torrents_keep_their_limits():
    assert plan(("trailer.mp4", MB), *many(10, "{}.iso", 90 * MB)) == [("video", 1)] + [("file", 1)] * 10  # 主体不是视频
    assert plan(*many(10, "{}.pdf")) == [("file", 1)] * 10
    assert plan(*many(11, "{}.pdf")) == [("zip", 11)]
    assert plan(*many(30, "{}.mp3")) == plan(FILM, *many(30, "{}.mp3"))[1:] == [("file", 1)] * 30  # 音乐照样一首首发，能直接听
    assert plan(*many(31, "{}.mp3")) == [("zip", 31)]
