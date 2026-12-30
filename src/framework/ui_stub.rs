//! No-op stand-in for the debug overlay on builds without the `debug-ui` feature.

use crate::framework::context::Context;
use crate::framework::error::GameResult;
use crate::game::shared_game_state::SharedGameState;
use crate::scene::Scene;

pub struct UI;

impl UI {
    pub fn new(_ctx: &mut Context) -> GameResult<Self> {
        Ok(Self)
    }

    pub fn draw(&mut self, _state: &mut SharedGameState, _ctx: &mut Context, _scene: &mut Box<dyn Scene>) -> GameResult {
        Ok(())
    }
}
