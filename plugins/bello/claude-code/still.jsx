// Draws nothing. A surface alone knows whether the person asked for less motion, so this tells the card's module.
export default function Still(props, surface) {
  if (surface.state !== surface.isMotionReduced) {
    surface.setState(surface.isMotionReduced)
    surface.post({ isStill: surface.isMotionReduced })
  }
  return <surface.elements.Box />
}
