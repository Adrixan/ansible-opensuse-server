"""Smoke test of the manim role: Pango text in a brand font, LaTeX and a manim-dsa array."""
from manim import DOWN, Create, MathTex, Scene, Text, VGroup, Write
from manim_dsa import MArray


class Smoke(Scene):
    def construct(self) -> None:
        self.camera.background_color = "#121212"
        title = Text("Binärsuche", font="Space Grotesk", color="#4ADE80")
        formula = MathTex(r"O(\log_2 n)", color="#E0E0E0")
        array = MArray([1, 3, 5, 8, 13])
        VGroup(title, formula, array).arrange(DOWN, buff=0.5)
        self.play(Write(title), Write(formula), Create(array), run_time=1)
        self.wait(0.2)
